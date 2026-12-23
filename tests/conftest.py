"""
Rende importabili i moduli di src/ senza installare il pacchetto, e tiene i test lontani
dall'Ollama vero della macchina.

I test girano senza modelli e senza rete: danno lo stesso esito su macOS, Linux e Windows.
"""
import os
import sys

RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(RADICE, "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import pytest

from verice import impostazioni, sottofondo

# Le prove in sottofondo partono dopo un minuto senza chiamate: in una suite che dura di più partirebbero
# davvero, verso l'Ollama della macchina. Qui e non in una fixture: vale anche per le app create da fixture di
# modulo. I test del sottofondo passano la loro attesa.
sottofondo.ATTESA = float("inf")


@pytest.fixture
def pacchetti_attivi(monkeypatch):
    """Sviluppo e Sicurezza accesi, come dopo i due interruttori di «Pacchetti»: per le prove dei loro strumenti.
    Le altre girano con i predefiniti veri, cioè spenti. Vale anche per le app già create da fixture di modulo:
    le impostazioni si rileggono a ogni richiesta."""
    for p in ("sviluppo", "sicurezza"):
        monkeypatch.setitem(impostazioni.PREDEFINITE, f"pacchetto_{p}_attivo", True)


@pytest.fixture(autouse=True)
def _verice_senza_ollama_vero(monkeypatch):
    """Nessun test di Verice interroga o scarica i modelli dell'Ollama vero della macchina:
    i motori finti dei test usano gli URL standard (127.0.0.1:11434), e senza questo una
    prova potrebbe togliere dalla memoria un modello che l'utente sta usando. I test che
    provano la gestione della memoria passano a crea_app le loro sonde."""
    motori = sys.modules.get("verice.motori")
    if motori is not None:
        # Telemetria dei tok/s (calibrazione.registra_velocita): spenta finché non è un crea_app dei
        # test a indicare la sua cartella temporanea. Senza, un test potrebbe scrivere misure nella
        # cartella dati vera dell'utente.
        monkeypatch.setattr(motori, "CARTELLA_TELEMETRIA", None)
    server = sys.modules.get("verice.server")
    if server is not None:
        monkeypatch.setattr(server, "modelli_in_memoria",
                            lambda motore, client=None: {"gestibile": motore.tipo == "ollama", "raggiungibile": False,
                                                         "modelli": []})
        monkeypatch.setattr(server, "scarica_modello",
                            lambda motore, modello, client=None, timeout=3.0:
                            {"ok": False, "modello": modello, "motivo": "test: Ollama finto"})
        # Titolo proposto dal modello dopo la prima risposta (Blocco 1): spento, perché molti test
        # contano le chiamate a chat_stream. I test dei titoli lo riaccendono.
        monkeypatch.setattr(server, "TITOLO_DAL_MODELLO", False)
    yield
