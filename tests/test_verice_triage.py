"""Triage del vestito Programmatore (src/verice/vestiti/codice/codice.py): prima di scrivere
codice, premesse, dati mancanti e limiti della sandbox. Offline: modello finto, niente Docker."""
import json

import pytest

from verice.vestiti.codice import codice

CODICE_OK = """```python file=soluzione.py
def somma(a, b):
    return a + b  # C1
```

```python file=test_soluzione.py
import unittest
from soluzione import *
class T(unittest.TestCase):
    def test_a(self):
        self.assertEqual(somma(1, 2), 3)
```

Somma due numeri."""

BLOCCO_730 = {
    "procedi": False,
    "premesse_errate": ["Il 730 non si calcola dalla sola RAL: servono redditi, detrazioni e ritenute già versate."],
    "dati_mancanti": ["Aliquote IRPEF e addizionali dell'anno d'imposta"],
    "limiti_sandbox": ["La GUI non si può verificare in una sandbox senza schermo"],
    "risposta_utente": "Vuoi il netto in busta paga dalla RAL o il conguaglio del 730?",
}
PROCEDI_CON_GUI = {"procedi": True, "premesse_errate": [], "dati_mancanti": [],
                   "limiti_sandbox": ["Interfaccia grafica Tkinter"], "risposta_utente": ""}


class ModelloFinto:
    """chat_completa finta: il triage si riconosce dallo schema imposto."""

    def __init__(self, triage, codice=CODICE_OK):
        self.triage, self.codice, self.chiamate = triage, codice, []

    def __call__(self, motore, modello, messaggi, **kw):
        self.chiamate.append({"messaggi": messaggi, **kw})
        if kw.get("schema") is not None:
            if isinstance(self.triage, Exception):
                raise self.triage
            return (self.triage if isinstance(self.triage, str) else json.dumps(self.triage)), {"motivo": "stop"}
        return self.codice, {"motivo": "stop"}

    @property
    def generazioni(self):
        return [c for c in self.chiamate if c.get("schema") is None]


def _docker_vietato(*a, **k):
    raise AssertionError("Docker non va invocato")


def _esegui_tutto_passa(file, moduli):
    return {"stato": "completato", "test": {f"{m}.T.test_a": {"esito": "passato"} for m in moduli}}


@pytest.fixture
def modello(monkeypatch):
    def fai(triage, **kw):
        m = ModelloFinto(triage, **kw)
        monkeypatch.setattr(codice, "chat_completa", m)
        return m
    return fai


# ── blocco ───────────────────────────────────────────────────────────────────

def test_premesse_errate_bloccano_senza_candidati_ne_docker(modello):
    m = modello(BLOCCO_730)
    ev = list(codice.risolvi(None, "m", "calcola il 730 dalla RAL con IRPEF e aggiungi una GUI",
                             docker=True, esegui=_docker_vietato))
    assert ev[0] == {"tipo": "stato", "testo": "Rapida · " + codice.STATO_TRIAGE, "passo": 1, "passi": 3}
    assert [e["tipo"] for e in ev] == ["stato", "risultato"]         # nessun «Scrivo il candidato»
    assert len(m.chiamate) == 1 and m.generazioni == []
    fine = ev[-1]
    assert fine["dettagli"]["verificato"] is False and fine["dettagli"]["chiarimento"] is True
    assert fine["dettagli"]["triage"]["premesse_errate"] == BLOCCO_730["premesse_errate"]
    testo = fine["testo"]
    assert testo.startswith(codice.MARCATORE_CHIARIMENTO)
    for frase in ("RAL", "Aliquote IRPEF", "senza schermo", "netto in busta paga", "procedi"):
        assert frase in testo


def test_chiamata_di_triage_leggera_a_temperatura_zero_con_schema(modello):
    m = modello(BLOCCO_730)
    storia = [{"role": "user", "content": f"messaggio {i}"} for i in range(10)]
    list(codice.risolvi(None, "m", "x", storia, docker=False))
    t = m.chiamate[0]
    assert t["temperatura"] == 0.0 and t["schema"] == codice.SCHEMA_TRIAGE
    assert t["max_token"] == codice.MAX_TOKEN_TRIAGE
    assert [x["content"] for x in t["messaggi"][1:-1]] == [f"messaggio {i}" for i in range(4, 10)]   # storia[-6:]
    assert t["messaggi"][-1]["content"].endswith("x")


# ── sblocco: niente loop di domande ──────────────────────────────────────────

def test_dopo_un_chiarimento_si_procede_anche_se_il_triage_ribloccherebbe(modello):
    m = modello(BLOCCO_730)
    storia = [{"role": "user", "content": "calcola il 730 dalla RAL"},
              {"role": "assistant", "content": codice.formatta_chiarimento(codice.valida_triage(BLOCCO_730))}]
    fine = list(codice.risolvi(None, "m", "intendevo il netto mensile, RAL 30000", storia, docker=False))[-1]
    assert "chiarimento" not in fine["dettagli"] and "def somma" in fine["testo"]
    assert fine["dettagli"]["triage"]["forzato"] == "chiarimento già chiesto al turno precedente"
    # I punti non chiariti diventano assunzioni dichiarate, nel prompt e nella risposta.
    sistema = m.generazioni[0]["messaggi"][0]["content"]
    assert "Aliquote IRPEF" in sistema and "DA CONFERMARE" in sistema
    assert "Da confermare" in fine["testo"]


@pytest.mark.parametrize("richiesta", ["procedi pure con assunzioni dichiarate", "Vai avanti così", "prosegui"])
def test_procedi_esplicito_dell_utente_sblocca(modello, richiesta):
    modello(BLOCCO_730)
    fine = list(codice.risolvi(None, "m", richiesta, docker=False))[-1]
    assert fine["dettagli"].get("chiarimento") is None and fine["dettagli"]["triage"]["forzato"]


def test_solo_dati_mancanti_non_bloccano_e_diventano_assunzioni(modello):
    """Regola dell'autore (7/12), nel codice: si blocca solo per premesse errate. Il caso è quello
    misurato dal vivo: il 26B fermava una calcolatrice Tkinter chiara per chiedere il layout."""
    m = modello({"procedi": False, "premesse_errate": [], "dati_mancanti": ["Layout dei tasti"],
                 "limiti_sandbox": ["Interfaccia Tkinter"], "risposta_utente": "Specifica il layout."})
    fine = list(codice.risolvi(None, "m", "calcolatrice Tkinter con le 4 operazioni", docker=True,
                               esegui=_esegui_tutto_passa))[-1]
    assert fine["dettagli"].get("chiarimento") is None and fine["dettagli"]["verificato"] is True
    assert fine["dettagli"]["triage"]["forzato"].startswith("nessuna premessa errata")
    sistema = m.generazioni[0]["messaggi"][0]["content"]
    assert "Layout dei tasti" in sistema and "DA CONFERMARE" in sistema and "Interfaccia Tkinter" in sistema
    assert "Da confermare" in fine["testo"] and "Layout dei tasti" in fine["testo"]
    assert "Limiti di verifica in sandbox" in fine["testo"]
    assert "Specifica il layout" not in fine["testo"]             # la domanda non arriva all'utente


def test_premesse_segnalate_con_procedi_non_bloccano_ma_si_dichiarano(modello):
    m = modello(BLOCCO_730 | {"procedi": True})
    fine = list(codice.risolvi(None, "m", "x", docker=False))[-1]
    assert fine["dettagli"].get("chiarimento") is None and len(m.generazioni) == 1
    assert "Il 730 non si calcola dalla sola RAL" in fine["testo"] and "Da confermare" in fine["testo"]


@pytest.mark.parametrize("premesse,blocca", [([], False), (["premessa sbagliata"], True)])
def test_regola_di_blocco_deterministica(monkeypatch, premesse, blocca):
    esito = {"procedi": False, "premesse_errate": premesse, "dati_mancanti": ["d"], "limiti_sandbox": [],
             "risposta_utente": "r"}
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (json.dumps(esito), {}))
    t = codice.triage(None, "m", "richiesta senza la parola magica")
    assert t["procedi"] is (not blocca) and ("forzato" in t) is (not blocca)


def test_il_modello_puo_dire_procedi_da_solo(modello):
    m = modello(BLOCCO_730 | {"procedi": True, "premesse_errate": [], "risposta_utente": ""})
    fine = list(codice.risolvi(None, "m", "netto mensile con aliquote 2026 che ti scrivo sotto", docker=False))[-1]
    assert "forzato" not in fine["dettagli"]["triage"] and len(m.generazioni) == 1


# ── limiti della sandbox (GUI) ───────────────────────────────────────────────

def test_gui_separa_la_logica_e_l_avviso_e_visibile(modello):
    m = modello(PROCEDI_CON_GUI)
    ev = list(codice.risolvi(None, "m", "somma con una finestra Tkinter", docker=True, esegui=_esegui_tutto_passa))
    fine = ev[-1]
    assert fine["dettagli"]["verificato"] is True
    for g in m.generazioni:                                          # tutti e 3 i candidati
        sistema = g["messaggi"][0]["content"]
        assert "Interfaccia grafica Tkinter" in sistema and "__main__" in sistema and "SOLO dentro" in sistema
    assert "Limiti di verifica in sandbox" in fine["testo"] and "Interfaccia grafica Tkinter" in fine["testo"]
    assert "Da confermare" not in fine["testo"]


def test_limiti_arrivano_anche_alla_riparazione(modello):
    m = modello(PROCEDI_CON_GUI)

    def esegui(file, moduli):        # il primo giro fallisce tutto: si ripara
        ok = "C9" in file["soluzione.py"]
        return {"stato": "completato", "test": {f"{x}.T.test_a": {"esito": "passato" if ok else "fallito"} for x in moduli}}
    list(codice.risolvi(None, "m", "x", docker=True, esegui=esegui))
    riparazione = m.generazioni[-1]["messaggi"]
    assert riparazione[-1]["role"] == "user" and "Interfaccia grafica Tkinter" in riparazione[0]["content"]


def test_senza_docker_i_limiti_si_dichiarano_comunque(modello):
    modello(PROCEDI_CON_GUI)
    testo = list(codice.risolvi(None, "m", "x", docker=False))[-1]["testo"]
    assert "Non verificato" in testo and "Limiti di verifica in sandbox" in testo


# ── fail-open ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("guasto", [
    "non è JSON", "{\"procedi\": tru", "[1, 2]", json.dumps({"procedi": "no"}),
    json.dumps({"procedi": False, "premesse_errate": [], "dati_mancanti": [], "risposta_utente": ""}),   # blocco senza motivi
    json.dumps({"procedi": False, "dati_mancanti": "una stringa"}),
    RuntimeError("Ollama: timeout"),
])
def test_triage_guasto_lascia_procedere(modello, guasto):
    m = modello(guasto)
    fine = list(codice.risolvi(None, "m", "somma due numeri", docker=False))[-1]
    assert "def somma" in fine["testo"] and len(m.generazioni) == 1
    assert fine["dettagli"]["triage"]["valido"] is False and fine["dettagli"]["triage"]["procedi"] is True


def test_json_tra_prosa_e_recinti_si_legge():
    testo = 'Ecco il risultato:\n```json\n{"procedi": false, "premesse_errate": ["x {non chiusa"], ' \
            '"dati_mancanti": [], "limiti_sandbox": [], "risposta_utente": "spiega"}\n```\nFine.'
    t = codice.valida_triage(codice.leggi_json(testo))
    assert t["procedi"] is False and t["premesse_errate"] == ["x {non chiusa"] and t["risposta_utente"] == "spiega"
    assert codice.leggi_json("{rotto { \"a\": 1}") == {"a": 1}
    assert codice.leggi_json("niente") is None


def test_voci_del_triage_normalizzate_e_limitate():
    t = codice.valida_triage({"procedi": True, "premesse_errate": ["  a \n b  ", 3, ""],
                              "dati_mancanti": [f"d{i}" for i in range(20)], "limiti_sandbox": None})
    assert t["premesse_errate"] == ["a b"] and len(t["dati_mancanti"]) == codice.MAX_VOCI_TRIAGE
    assert t["limiti_sandbox"] == [] and t["risposta_utente"] == ""


def test_triage_spento_non_chiama_il_modello_in_piu(modello):
    m = modello(BLOCCO_730)
    ev = list(codice.risolvi(None, "m", "x", docker=False, triage=False))
    assert codice.STATO_TRIAGE not in [e.get("testo") for e in ev]
    assert len(m.chiamate) == 1 and m.generazioni == m.chiamate
    assert ev[-1]["dettagli"]["triage"] is None


def test_prompt_di_generazione_non_invita_a_indovinare_in_silenzio():
    assert "scegli l'interpretazione più ragionevole" not in codice.PROMPT_SISTEMA
    assert "Non inventare" in codice.PROMPT_SISTEMA and "DA CONFERMARE" in codice.PROMPT_SISTEMA


def test_schema_compatibile_con_le_api_openai_in_modo_strict():
    s = codice.SCHEMA_TRIAGE
    assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"])
