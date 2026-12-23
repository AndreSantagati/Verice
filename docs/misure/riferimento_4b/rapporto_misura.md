# Riferimento mancante: misura

Ollama 0.40.25, iniziata 2026-12-23T20:43:55+00:00.

## qwen3.5:4b

### 1 evidenza (190 coppie)

| braccio | giuste | metrica vecchia | approvate a torto | coerenti approvate | «non trovata» a torto | da verificare | passaggio sbagliato | coerenti contraddette | non riferibili contraddette su distrattore | risposte guaste | chiamate | secondi |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| oggi | 118 | 123 | 6 | 45 | 5 | 60 | 0 | 1 | 0 | 0 | 1.0 | 1.22 |
| ricollega | 160 | 165 | 6 | 45 | 5 | 18 | 0 | 1 | 0 | 0 | 1.24 | 1.35 |
| collega_python | 118 | 123 | 6 | 45 | 5 | 60 | 0 | 1 | 0 | 0 | 1.0 | 1.22 |
| schema_id_prima | 125 | 171 | 6 | 45 | 58 | 0 | 0 | 1 | 0 | 0 | 1.0 | 1.17 |
| schema_esito_prima | 171 | 175 | 11 | 55 | 5 | 1 | 0 | 2 | 0 | 1 | 1.0 | 1.34 |

### 5 evidenze (190 coppie)

| braccio | giuste | metrica vecchia | approvate a torto | coerenti approvate | «non trovata» a torto | da verificare | passaggio sbagliato | coerenti contraddette | non riferibili contraddette su distrattore | risposte guaste | chiamate | secondi |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| oggi | 108 | 124 | 10 | 48 | 15 | 55 | 2 | 0 | 0 | 0 | 1.0 | 1.37 |
| ricollega | 148 | 164 | 10 | 48 | 15 | 13 | 2 | 2 | 0 | 0 | 1.22 | 1.51 |
| collega_python | 108 | 124 | 10 | 48 | 15 | 55 | 2 | 0 | 0 | 0 | 1.0 | 1.37 |
| schema_id_prima | 109 | 169 | 10 | 48 | 68 | 1 | 2 | 0 | 0 | 0 | 1.0 | 1.3 |
| schema_esito_prima | 153 | 166 | 20 | 55 | 11 | 1 | 2 | 3 | 0 | 0 | 1.0 | 1.43 |

Esito di `collega_python`: non serve 266, passo vuoto 114.

Risposte guaste: `schema_esito_prima` tagliata 1.

### Regola

| braccio | vinte/perse con 5 | p (Holm) | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---:|---:|---|---|---|---|---|---|---|
| ricollega | 34/0 | 0.0 | sì | sì | sì | sì | sì | sì | sì |
| collega_python | 0/0 | 1.0 | NO | sì | sì | sì | sì | sì | sì |
| schema_id_prima | 1/0 | 1.0 | NO | sì | sì | sì | NO | sì | sì |
| schema_esito_prima | 35/1 | 0.0 | sì | sì | NO | sì | sì | sì | sì |

**Scelto: ricollega**

Dati di sviluppo: prima di pubblicare serve la conferma su clausole nuove.
