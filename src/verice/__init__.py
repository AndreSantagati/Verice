"""
Verice — assistente locale in chat, per macOS, Windows e Linux.

Un'app web servita solo su 127.0.0.1 che parla con un modello locale (Ollama,
LM Studio o llama.cpp) e instrada la richiesta secondo il modo scelto:

- **chat**: conversazione libera in streaming, anche su documenti e cartelle locali tramite i Progetti;
- **codice**: più candidati Python scritti dal modello con i propri test,
  eseguiti nella sandbox Docker (vestiti/codice/sandbox.py); si mostra quello che ne supera di più.

Vincolo di prodotto: solo locale. Il server ascolta solo
sull'interfaccia di loopback e rifiuta qualunque URL di modello non locale
(`verice.locale.verifica_locale`). Nessuna risorsa esterna nella pagina.
"""

VERSIONE = "0.1.0"
