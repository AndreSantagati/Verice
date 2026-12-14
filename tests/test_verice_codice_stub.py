"""Programmatore: script dell'utente e sandbox dei test sono due cose diverse, e una simulazione
non vince il confronto fra candidati (src/verice/vestiti/codice/codice.py).

Due prove dal vivo sulla stessa richiesta («uno script che faccia reverse engineering di un
programma dato il path»): un modello grande rifiutava di leggere un percorso («incollami il file»),
confondendo i limiti della sandbox dei test con quelli dello script; un 4B scriveva
`return f"Analisi simulata per: {file_path}"` con test facili e vinceva il confronto fra 3 candidati.
Offline: modello finto, esecuzione finta, niente Docker.
"""
import json

import pytest

from verice.vestiti.codice import codice

RICHIESTA = "Creami uno script che faccia reverse engineering di un programma dato il path"

STUB = '''def reverse_engineer(file_path):
    return f"Analisi simulata per: {file_path}"
'''
STUB_CON_MAIN = STUB + '''

def main():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("path")
    print(reverse_engineer(p.parse_args().path))
'''
REALE = '''import hashlib
from pathlib import Path


def reverse_engineer(file_path):
    dati = Path(file_path).read_bytes()
    formato = "ELF" if dati[:4] == b"\\x7fELF" else "PE" if dati[:2] == b"MZ" else "sconosciuto"
    stringhe = [s for s in dati.split(b"\\0") if len(s) >= 4]
    return {"formato": formato, "byte": len(dati), "sha256": hashlib.sha256(dati).hexdigest(),
            "stringhe": len(stringhe)}
'''


def _risposta(soluzione: str, n_test: int = 6) -> str:
    test = "\n".join(f"    def test_{i}(self):\n        self.assertTrue(True)" for i in range(n_test))
    return (f"```python file=soluzione.py\n{soluzione}```\n\n```python file=test_soluzione.py\n"
            f"import unittest\nfrom soluzione import *\nclass T(unittest.TestCase):\n{test}\n```\n\nSpiegazione.")


# ── 1. prompt: lo script può leggere percorsi veri, i test usano file temporanei ─────────────

def test_triage_separa_lo_script_dalla_sandbox_dei_test():
    p = codice.PROMPT_TRIAGE
    assert "solo l'esecuzione dei test automatici" in p
    assert "pathlib" in p and "argparse" in p and "percorso" in p
    # non rifiuta uno script che prende un percorso e non chiede di incollare il file
    assert "Non rifiutare" in p and "non chiedere di incollare" in p
    assert "formato del file" in p                       # i chiarimenti legittimi restano ammessi
    # la lettura di file da un percorso non è un limite della sandbox
    assert "file o servizi esterni" not in p and "senza file esterni" not in p


def test_generazione_testa_i_file_con_file_temporanei_e_vieta_le_simulazioni():
    p = codice.PROMPT_SISTEMA
    assert "niente file fuori dalla cartella corrente" not in p
    assert "solo l'esecuzione dei test automatici" in p
    assert "tempfile" in p and "pathlib" in p and "argparse" in p
    for pezzo in ("struct", "hashlib"):
        assert pezzo in p, pezzo
    assert "Analisi simulata" in p and "segnaposto" in p and "TODO" in p and "NotImplementedError" in p


# ── 2. rilevatore deterministico delle implementazioni finte ────────────────────────────────

@pytest.mark.parametrize("sorgente", [
    STUB,
    STUB_CON_MAIN,
    "def analizza(p):\n    pass\n",
    "def analizza(p):\n    ...\n",
    "def analizza(p):\n    \"\"\"Analizza il file.\"\"\"\n    raise NotImplementedError\n",
    "def analizza(p):\n    raise NotImplementedError('da fare')\n",
    "def analizza(p):\n    return 'risultato'\n",
    # indizio di simulazione nel commento, nella docstring o nel nome, con un corpo banale
    "def analizza(p):\n    # simulazione: qui andrebbe l'analisi vera\n    esito = {'file': p}\n    return esito\n",
    "def carica(p):\n    \"\"\"Versione finta per la prova.\"\"\"\n    return {'ok': True}\n",
    "def dati_placeholder(p):\n    return [1, 2, 3]\n",
    "class Analizzatore:\n    def analizza(self, p):\n        return f'Analisi simulata di {p}'\n",
])
def test_stub_riconosciuti(sorgente):
    assert codice.e_stub(sorgente), sorgente
    assert codice.funzioni_stub(sorgente)


@pytest.mark.parametrize("sorgente", [
    REALE,
    # una simulazione VERA (Monte Carlo, dadi) chiama codice che lavora: non è un segnaposto
    "import random\n\ndef simula_lancio():\n    return random.randint(1, 6)\n",
    # un __repr__ o una proprietà con una stringa fissa accanto a logica vera
    REALE + "\n\nclass Esito:\n    def __repr__(self):\n        return f'Esito()'\n\n"
            "    @property\n    def tipo(self):\n        return 'binario'\n",
    # una costante senza parametri accanto a logica vera (non ignora nessun input)
    REALE + "\n\ndef versione():\n    return '1.0'\n",
    # metodi astratti: il segnaposto è voluto
    "from abc import ABC, abstractmethod\n\nclass Base(ABC):\n    @abstractmethod\n    def analizza(self, p):\n"
    "        ...\n\nclass Vera(Base):\n    def analizza(self, p):\n        return open(p, 'rb').read()[:4]\n",
    # codice senza funzioni o che non si compila: ci pensano gli altri controlli
    "print(sum(range(10)))\n",
    "def rotto(:\n",
    "",
])
def test_implementazioni_vere_non_sono_stub(sorgente):
    assert not codice.e_stub(sorgente), sorgente


def test_lo_stub_perde_il_confronto_anche_se_supera_piu_test():
    stub = codice.Candidato(1, STUB, "test", esiti={f"test_c1.T.test_{i}": "passato" for i in range(8)})
    vero = codice.Candidato(2, REALE, "test", esiti={f"test_c2.T.test_{i}": "passato" for i in range(5)})
    assert codice.punteggio(stub) > codice.punteggio(vero)
    assert codice.scegli([stub, vero]) is vero
    assert codice.scegli([stub]) is stub                 # se c'è solo lui resta, ma va dichiarato


# ── torneo e verdetto dentro risolvi ─────────────────────────────────────────────────────────

PROCEDI = {"procedi": True, "premesse_errate": [], "dati_mancanti": [], "limiti_sandbox": [], "risposta_utente": ""}


class ModelloFinto:
    """Il triage dallo schema; le generazioni in ordine dalla lista (l'ultima si ripete)."""

    def __init__(self, risposte):
        self.risposte, self.chiamate = list(risposte), []

    def __call__(self, motore, modello, messaggi, **kw):
        self.chiamate.append({"messaggi": messaggi, **kw})
        if kw.get("schema") is not None:
            return json.dumps(PROCEDI), {"motivo": "stop"}
        n = len([c for c in self.chiamate if c.get("schema") is None])
        return self.risposte[min(n, len(self.risposte)) - 1], {"motivo": "stop"}


def _esecuzione(file, moduli):
    """La simulazione supera tutti i suoi 6 test e uno di ciascun altro candidato (8/12); il codice vero
    2 test di ciascun candidato vero e nessuno della simulazione (4/12). Come nella prova dal vivo, a
    contare solo i test vincerebbe la simulazione."""
    simulata = "simulata" in file["soluzione.py"]
    test = {}
    for m in moduli:
        propri = m == "test_c1"
        for i in range(6 if propri else 3):
            passa = (simulata and (propri or i < 1)) or (not simulata and not propri and i < 2)
            test[f"{m}.T.test_{i}"] = {"esito": "passato" if passa else "fallito"}
    return {"stato": "completato", "test": test}


def test_approfondita_sceglie_il_candidato_vero_contro_la_simulazione(monkeypatch):
    m = ModelloFinto([_risposta(STUB), _risposta(REALE, 3), _risposta(REALE, 3)])
    monkeypatch.setattr(codice, "chat_completa", m)
    fine = list(codice.risolvi(None, "m", RICHIESTA, docker=True, esegui=_esecuzione, modalita="approfondita"))[-1]
    d = fine["dettagli"]
    assert d["punteggi"][1] > d["punteggi"][d["scelto"]]            # la simulazione supera più test…
    assert d["scelto"] != 1 and d["verificato"] is True             # …ma vince il codice vero
    assert d["stub"] == [1] and not d.get("simulazione")
    assert "Path(file_path).read_bytes()" in fine["testo"] and "simulata" not in fine["testo"]
    assert "Attenzione" not in fine["testo"]


def test_solo_simulazioni_avviso_esplicito_e_non_verificato(monkeypatch):
    m = ModelloFinto([_risposta(STUB)])                              # anche la correzione resta finta
    monkeypatch.setattr(codice, "chat_completa", m)
    fine = list(codice.risolvi(None, "m", RICHIESTA, docker=True, esegui=_esecuzione))[-1]
    assert fine["dettagli"]["verificato"] is False and fine["dettagli"]["simulazione"] is True
    assert ("Attenzione: il modello ha restituito una simulazione/segnaposto invece di un'implementazione "
            "reale (prova un modello più capace o precisa la richiesta).") in fine["testo"]
    assert "**Verifica" not in fine["testo"]                         # niente «supera N test» come successo
    assert "reverse_engineer" in fine["testo"]                       # dice quale funzione è finta
    # prima di arrendersi ha chiesto una correzione che nomina il problema
    correzione = m.chiamate[-1]["messaggi"][-1]["content"]
    assert "simulazione" in correzione and "reverse_engineer" in correzione


def test_la_correzione_che_scrive_codice_vero_vince_sulla_simulazione(monkeypatch):
    m = ModelloFinto([_risposta(STUB), _risposta(REALE)])
    monkeypatch.setattr(codice, "chat_completa", m)
    fine = list(codice.risolvi(None, "m", RICHIESTA, docker=True, esegui=_esecuzione))[-1]
    assert fine["dettagli"]["verificato"] is True and not fine["dettagli"].get("simulazione")
    assert "Path(file_path).read_bytes()" in fine["testo"] and "Attenzione" not in fine["testo"]


def test_senza_docker_la_simulazione_si_dichiara_comunque(monkeypatch):
    monkeypatch.setattr(codice, "chat_completa", ModelloFinto([_risposta(STUB)]))
    fine = list(codice.risolvi(None, "m", RICHIESTA, docker=False))[-1]
    assert fine["dettagli"]["simulazione"] is True and "Attenzione: il modello ha restituito" in fine["testo"]


# ── 3. punteggiatura dei riquadri ────────────────────────────────────────────────────────────

def test_nessun_doppio_punto_nei_riquadri_e_nella_nota():
    triage = {"procedi": True, "premesse_errate": [], "dati_mancanti": ["Formato del file da analizzare."],
              "limiti_sandbox": ["Interfaccia grafica Tkinter.", "Lettura interattiva da tastiera."],
              "risposta_utente": ""}
    c = codice.Candidato(1, REALE, "import unittest", esiti={"test_c1.T.test_0": "passato"})
    testo = codice._formatta(c, [c], set(), verificato=True, triage=triage)
    riga = next(r for r in testo.splitlines() if "Limiti di verifica in sandbox" in r)
    assert ".." not in riga and "Lettura interattiva da tastiera. Queste parti" in riga
    assert ".." not in next(r for r in testo.splitlines() if "Da confermare" in r)
    assert ".." not in codice._nota_generazione(triage)
    # senza punto finale il punto si aggiunge come prima
    triage["limiti_sandbox"] = ["Interfaccia grafica Tkinter"]
    assert "Interfaccia grafica Tkinter. Queste parti" in codice._formatta(c, [c], set(), verificato=True, triage=triage)
