# Memoria di casi: sviluppo

Misura del 2026-12-16 · Darwin, Apple M5 Pro, 24.0 GiB di RAM · Ollama 0.40.22 · banco `3437bb1d546717ad`

**Casi di sviluppo: servono a scegliere, non a dimostrare.** Le quote qui sono ottimiste.

Pesi: `qwen3.5:4b` ; `gemma4:e4b` 4c27e0f5b5ad; `gemma4:12b` 1278394b6936 + 675ad6e68101; `gemma4:26b-a4b-it-qat` 4c856523d61d + d8e2de16e175

## debolezza

| Modello | Braccio | Giusti (95%) | Casi | Mediana |
|---|---|---|---|---|
| nessuno | voto | 50% (45–56) | 300 | 0.00 s |
| nessuno | classificatore | 70% (65–75) | 300 | 0.00 s |
| qwen3.5:4b | nudo | 25% (20–30) | 300 | 0.15 s |
| qwen3.5:4b | elenco | 42% (37–48) | 300 | 0.16 s |
| qwen3.5:4b | simili | 55% (50–61) | 300 | 0.46 s |
| qwen3.5:4b | confine | 63% (58–69) | 300 | 0.51 s |
| gemma4:e4b | nudo | 30% (25–36) | 300 | 0.18 s |
| gemma4:e4b | elenco | 55% (50–61) | 300 | 0.17 s |
| gemma4:e4b | simili | 56% (50–62) | 300 | 0.36 s |
| gemma4:e4b | confine | 61% (56–67) | 300 | 0.33 s |
| gemma4:12b | nudo | 42% (37–48) | 300 | 0.50 s |
| gemma4:12b | elenco | 59% (54–65) | 300 | 0.42 s |
| gemma4:12b | simili | 63% (58–69) | 300 | 1.32 s |
| gemma4:12b | confine | 65% (59–70) | 300 | 1.25 s |
| gemma4:26b-a4b-it-qat | nudo | 48% (43–54) | 300 | 0.21 s |
| gemma4:26b-a4b-it-qat | elenco | 60% (54–65) | 300 | 0.21 s |
| gemma4:26b-a4b-it-qat | simili | 64% (59–70) | 300 | 1.18 s |
| gemma4:26b-a4b-it-qat | confine | 69% (64–74) | 300 | 1.24 s |
| gemma4:26b-a4b-it-qat | ragiona (14 tagliate) | 52% (37–67) | 40 | 24.42 s |

## gravita

| Modello | Braccio | Giusti (95%) | Casi | Mediana |
|---|---|---|---|---|
| nessuno | voto | 60% (54–65) | 300 | 0.00 s |
| nessuno | classificatore | 65% (59–70) | 300 | 0.00 s |
| qwen3.5:4b | elenco | 60% (54–65) | 300 | 0.18 s |
| qwen3.5:4b | simili | 63% (57–68) | 300 | 0.30 s |
| qwen3.5:4b | confine | 58% (52–63) | 300 | 0.36 s |
| gemma4:e4b | elenco | 43% (38–49) | 300 | 0.11 s |
| gemma4:e4b | simili | 60% (54–65) | 300 | 0.28 s |
| gemma4:e4b | confine | 45% (39–50) | 300 | 0.28 s |
| gemma4:12b | elenco | 55% (50–61) | 300 | 0.38 s |
| gemma4:12b | simili | 67% (61–72) | 300 | 1.14 s |
| gemma4:12b | confine | 62% (56–67) | 300 | 1.11 s |
| gemma4:26b-a4b-it-qat | elenco | 50% (44–55) | 300 | 0.17 s |
| gemma4:26b-a4b-it-qat | simili | 67% (62–72) | 300 | 1.19 s |
| gemma4:26b-a4b-it-qat | confine | 59% (53–64) | 300 | 1.20 s |
| gemma4:26b-a4b-it-qat | ragiona (4 tagliate) | 48% (33–63) | 40 | 13.21 s |

## tecnica

| Modello | Braccio | Giusti (95%) | Casi | Mediana |
|---|---|---|---|---|
| nessuno | voto | 45% (38–51) | 235 | 0.00 s |
| nessuno | classificatore | 52% (46–59) | 235 | 0.00 s |
| qwen3.5:4b | nudo | 9% (6–13) | 235 | 0.24 s |
| qwen3.5:4b | elenco | 30% (24–36) | 235 | 0.25 s |
| qwen3.5:4b | simili | 44% (38–50) | 235 | 0.32 s |
| qwen3.5:4b | confine | 49% (43–56) | 235 | 0.19 s |
| gemma4:e4b | nudo | 21% (16–26) | 235 | 0.15 s |
| gemma4:e4b | elenco | 30% (25–36) | 235 | 0.15 s |
| gemma4:e4b | simili | 51% (45–58) | 235 | 0.22 s |
| gemma4:e4b | confine | 54% (48–61) | 235 | 0.22 s |
| gemma4:12b | nudo | 31% (25–37) | 235 | 0.36 s |
| gemma4:12b | elenco | 39% (33–46) | 235 | 0.37 s |
| gemma4:12b | simili | 54% (48–60) | 235 | 0.68 s |
| gemma4:12b | confine | 54% (48–61) | 235 | 0.67 s |
| gemma4:26b-a4b-it-qat | nudo | 35% (29–42) | 235 | 0.18 s |
| gemma4:26b-a4b-it-qat | elenco | 49% (42–55) | 235 | 0.18 s |
| gemma4:26b-a4b-it-qat | simili | 55% (49–62) | 235 | 0.47 s |
| gemma4:26b-a4b-it-qat | confine | 54% (48–60) | 235 | 0.45 s |
| gemma4:26b-a4b-it-qat | ragiona (12 tagliate) | 42% (29–58) | 40 | 14.95 s |

## richiami

| Modello | Braccio | Giusti (95%) | Casi | Mediana |
|---|---|---|---|---|
| nessuno | voto | 77% (71–82) | 252 | 0.00 s |
| nessuno | classificatore | 81% (75–85) | 252 | 0.00 s |
| qwen3.5:4b | elenco | 23% (18–29) | 252 | 0.11 s |
| qwen3.5:4b | simili | 64% (58–70) | 252 | 0.40 s |
| qwen3.5:4b | confine | 58% (52–64) | 252 | 0.52 s |
| gemma4:e4b | elenco | 57% (51–63) | 252 | 0.13 s |
| gemma4:e4b | simili | 79% (74–84) | 252 | 0.34 s |
| gemma4:e4b | confine | 74% (68–79) | 252 | 0.33 s |
| gemma4:12b | elenco | 47% (41–53) | 252 | 0.41 s |
| gemma4:12b | simili | 78% (72–82) | 252 | 1.46 s |
| gemma4:12b | confine | 75% (70–80) | 252 | 1.39 s |
| gemma4:26b-a4b-it-qat | elenco | 63% (57–68) | 252 | 0.19 s |
| gemma4:26b-a4b-it-qat | simili | 79% (74–84) | 252 | 1.53 s |
| gemma4:26b-a4b-it-qat | confine | 74% (68–79) | 252 | 1.61 s |
| gemma4:26b-a4b-it-qat | ragiona (1 tagliate) | 50% (35–65) | 40 | 6.14 s |

