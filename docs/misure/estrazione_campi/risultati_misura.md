# Estrazione dei campi: risultati (misura)

Una corsa per modello, iniziata il 2026-12-23T14:20:13+00:00. Ollama 0.40.25, temperatura 0, seme 20261223. Protocollo e limiti: [README.md](README.md).

**Esito: non passa: la proposta si abbandona e resta il controllo di oggi.**

## `qwen3.5:4b`

| Braccio | Decise | Giuste | Sbagliate | Alterate dette `coerente` | Alterate segnalate | Coerenti riconosciute | Giuste a tre classi | Secondi per coppia |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `oggi` | 130 | 123 | 7 | 6 | 53 | 45 | 116 | 1.28 |
| `campi` | 136 | 111 | 25 | 2 | 79 | 14 | 79 | 2.95 |
| `campi_libero` | 133 | 110 | 23 | 2 | 76 | 11 | 74 | 4.08 |
| `comparatore_r3` | 41 | 21 | 20 | 19 | 9 | 9 | 18 | 0 |

- `campi` contro `oggi`, per clausola: 21 a 33, 12 pari, p = 0.1337.
- `campi_libero` contro `campi`, per clausola: 17 a 22, 27 pari, p = 0.5224.
- Condizioni `campi`: 1 **no**, 2 **no**, 3 **no**, 4 **no**.
- Condizioni `campi_libero`: 1 **no**, 2 **no**, 3 **no**, 4 **no**.

Giuste a due classi, per tipo:

| Tipo | N. | `oggi` | `campi` | `campi_libero` |
|---|---:|---:|---:|---:|
| C1 | 5 | 3 | 1 | 2 |
| C2 | 19 | 16 | 8 | 6 |
| C3 | 34 | 26 | 5 | 3 |
| E1 | 22 | 16 | 18 | 14 |
| E2 | 6 | 6 | 5 | 4 |
| E3 | 12 | 5 | 9 | 9 |
| E4 | 13 | 10 | 10 | 9 |
| E5 | 11 | 2 | 8 | 10 |
| E6 | 14 | 4 | 13 | 10 |
| E7 | 16 | 9 | 11 | 14 |
| E8 | 6 | 1 | 5 | 6 |
| N1 | 3 | 1 | 1 | 1 |
| N2 | 29 | 24 | 17 | 22 |

## `qwen3.5:9b`

| Braccio | Decise | Giuste | Sbagliate | Alterate dette `coerente` | Alterate segnalate | Coerenti riconosciute | Giuste a tre classi | Secondi per coppia |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `oggi` | 189 | 175 | 14 | 12 | 87 | 57 | 170 | 2.22 |
| `campi` | 134 | 108 | 26 | 1 | 76 | 14 | 77 | 4.16 |
| `campi_libero` | 132 | 107 | 25 | 0 | 77 | 12 | 76 | 6.05 |
| `comparatore_r3` | 41 | 21 | 20 | 19 | 9 | 9 | 18 | 0 |

- `campi` contro `oggi`, per clausola: 4 a 47, 15 pari, p = 0.0.
- `campi_libero` contro `campi`, per clausola: 15 a 15, 36 pari, p = 1.0.
- Condizioni `campi`: 1 **no**, 2 **no**, 3 **no**, 4 **no**.
- Condizioni `campi_libero`: 1 sì, 2 **no**, 3 **no**, 4 **no**.

Giuste a due classi, per tipo:

| Tipo | N. | `oggi` | `campi` | `campi_libero` |
|---|---:|---:|---:|---:|
| C1 | 5 | 5 | 0 | 0 |
| C2 | 19 | 19 | 8 | 9 |
| C3 | 34 | 33 | 6 | 3 |
| E1 | 22 | 22 | 15 | 18 |
| E2 | 6 | 6 | 6 | 6 |
| E3 | 12 | 11 | 11 | 8 |
| E4 | 13 | 12 | 8 | 10 |
| E5 | 11 | 10 | 9 | 8 |
| E6 | 14 | 12 | 11 | 11 |
| E7 | 16 | 13 | 11 | 12 |
| E8 | 6 | 1 | 5 | 4 |
| N1 | 3 | 2 | 1 | 0 |
| N2 | 29 | 29 | 17 | 18 |

Il dettaglio per lingua, dominio, direzione di E1, campo segnalato e motivi di astensione è in `riepilogo_misura.json`.

Coppie e codice hanno lo stesso autore: il lettore di quantità può essere favorito dalle forme scelte nelle coppie.
