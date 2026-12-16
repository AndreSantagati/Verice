"""docs/misure/memoria_casi: il banco della memoria di casi. Offline: Ollama è una funzione finta e i casi
sono inventati (attrezzi di un'officina), diversi da quelli misurati davvero."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

CARTELLA = Path(__file__).resolve().parents[1] / "docs" / "misure" / "memoria_casi"


def _carica(nome):
    spec = importlib.util.spec_from_file_location(f"memoria_casi_{nome}", CARTELLA / f"{nome}.py")
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


A, B = _carica("prepara"), _carica("prova")


def _caso(i, testo, etichetta, data="2026-01-01"):
    return {"id": f"c{i}", "data": data, "testo": testo, "etichette": [etichetta]}


ROSSI = [_caso(i, f"martello pesante ferro manico rotto numero {'abcdefgh'[i]}x", "Class I") for i in range(8)]
BLU = [_caso(i + 8, f"pennello setole vernice martello {'abcdefgh'[i]}y", "Class II") for i in range(8)]


# ---------- preparazione ----------

@pytest.mark.parametrize("testo,vietato", [
    ("Buffer overflow (CWE-787) in foo", "CWE"),
    ("Use after free in Blink. (Chromium security severity: High)", "High"),
    ("A flaw exists. The CVSS score is 9.8 and it is bad. More text", "9.8"),
    ("This critical severity issue allows access", "critical"),
    ("[X](https://attack.mitre.org/techniques/T1566) sent mail.(Citation: Y 2020)", "T1566"),
])
def test_la_risposta_non_resta_scritta_nel_testo(testo, vietato):
    assert vietato not in A.senza_spie(testo)


def test_la_pulizia_non_tocca_il_resto():
    assert A.senza_spie("An attacker with low privileges reads files in 1.2.3.") == "An attacker with low privileges reads files in 1.2.3."


def test_la_memoria_viene_sempre_prima_dello_sviluppo_e_lo_sviluppo_prima_della_prova():
    for p in A.PERIODI.values():
        assert p["memoria"][0] < p["memoria"][1] <= p["sviluppo"][0] < p["sviluppo"][1] <= p["prova"][0] < p["prova"][1]


def test_dividi_tiene_fuori_i_doppioni_i_gia_visti_e_rispetta_le_date():
    periodi = {"memoria": ("2026-01-01", "2026-02-01"), "sviluppo": ("2026-02-01", "2026-03-01"), "prova": ("2026-03-01", "2026-04-01")}
    lungo = "un testo abbastanza lungo da superare la lunghezza minima richiesta versione "
    parola = ["alfa", "beta", "gamma", "delta"]
    righe = [_caso(0, lungo + "1.0", "a", "2026-01-31"), _caso(1, lungo + "2.7", "a", "2026-03-02"),     # uguale, numeri a parte
             _caso(2, lungo + parola[1], "a", "2026-02-01"), _caso(3, lungo + parola[2], "a", "2026-03-31"),
             _caso(4, lungo + parola[3], "a", "2026-03-05"), _caso(5, "corto", "a", "2026-01-05"),
             _caso(6, lungo + "fuori periodo", "a", "2026-04-01")]
    d = A.dividi(righe, periodi, frozenset({"c4"}))
    assert {k: [r["id"] for r in v] for k, v in d.items()} == {"memoria": ["c0"], "sviluppo": ["c2"], "prova": ["c3"]}


# ---------- memoria e rivali ----------

def test_la_memoria_trova_i_simili_e_il_voto_li_conta():
    m = B.Memoria(ROSSI + BLU)
    vicini = m.cerca("manico di ferro rotto", 4)
    assert {m.casi[i]["etichette"][0] for i, _ in vicini} == {"Class I"}
    assert B.voti(m, vicini)[0] == ("Class I", pytest.approx(1.0))
    assert m.cerca("zzz", 4) == []


def test_il_confine_mostra_i_precedenti_delle_due_proposte_meta_e_meta():
    m, vicini = B.Memoria(ROSSI + BLU), [(i, 1.0) for i in range(16)]
    assert [(e, len(q)) for e, q in B.scegli_confine(m, vicini, ["Class II", "Class I"])] == [("Class II", 4), ("Class I", 4)]
    assert [e for e, _ in B.scegli_confine(m, vicini, ["Class III", "Class I"])] == ["Class I"]     # senza precedenti non si mostra


def test_il_classificatore_impara_e_da_sempre_lo_stesso_risultato():
    a, b = (B.Classificatore(ROSSI + BLU).classifica("vernice e setole") for _ in range(2))
    assert a == b and a[0][0] == "Class II" and a[0][1] > a[1][1]


@pytest.mark.parametrize("compito,testo,atteso", [
    ("debolezza", "CWE-20? No: cwe-79", "CWE-79"), ("tecnica", "T1059.001", "T1059"), ("tecnica", "niente", None),
    ("gravita", "**High**", "high"), ("richiami", "class iii", "Class III"), ("richiami", "Class II", "Class II"),
])
def test_si_legge_l_etichetta(compito, testo, atteso):
    assert B.leggi_etichetta(compito, testo) == atteso


# ---------- conti ----------

def test_il_test_dei_segni_torna_con_i_valori_noti():
    assert B.test_segni(14, 4) == pytest.approx(0.0309, abs=1e-4)
    assert B.test_segni(20, 10) == pytest.approx(0.0987, abs=1e-4)
    assert B.test_segni(0, 0) == 1.0


def _riga(braccio, modello, caso, risposta, p=0.9):
    return {"compito": "richiami", "braccio": braccio, "modello": modello, "caso": caso, "risposta": risposta, "p": p, "secondi": 0.1}


def _voti(piccolo_giusti, grande_giusti, base_giusti, n=100):
    giuste = {"richiami": {str(i): ["Class I"] for i in range(n)}}
    righe = []
    for i in range(n):
        for b, m, quanti in (("simili", "p", piccolo_giusti), ("elenco", "g", grande_giusti), ("voto", "", base_giusti), ("classificatore", "", base_giusti)):
            giusto = i < quanti
            righe.append(_riga(b, m, str(i), "Class I" if giusto else "Class II", 0.9 if giusto else 0.2))
    return B.Voti(righe, giuste)


def test_passa_solo_se_valgono_tutte_le_condizioni():
    v = _voti(80, 50, 60)
    s = B.scegli(v, ["richiami"], ["p"], "g")
    assert s["richiami"]["candidato"] == ["simili", "p"] and s["richiami"]["grande"] == ["elenco", "g"]
    assert B.giudica(v, s)["richiami"]["passa"]
    assert not B.giudica(_voti(80, 79, 60), s)["richiami"]["prove"]["batte il grande da solo"]
    assert not B.giudica(_voti(80, 50, 78), s)["richiami"]["prove"]["supera i rivali senza modello"]
    assert not B.giudica(_voti(40, 10, 20), s)["richiami"]["prove"]["sa quando tacere"]


# ---------- esecuzione ----------

@pytest.fixture
def banco(tmp_path, monkeypatch):
    c = {"nome": "richiami", "lingua": "en", "domanda": "Assess.", "forma": "Class I, II or III", "chiuso": True,
         "etichette": A.CLASSI_RICHIAMO, "memoria": ROSSI + BLU, "sviluppo": [_caso(90, "manico rotto", "Class I"), _caso(91, "setole", "Class II")],
         "prova": [_caso(95, "manico di ferro", "Class I")]}
    (tmp_path / "richiami.json").write_text(json.dumps(c), encoding="utf-8")
    stato = {"chiamate": [], "sha": "a" * 64}

    def chiama(url, percorso, corpo=None, timeout=0):
        stato["chiamate"].append((percorso, corpo))
        if percorso == "/api/version":
            return {"version": "0"}
        if percorso == "/api/show":
            return {"modelfile": f"FROM x/sha256-{stato['sha']}\nDRAFT x/sha256-{'b' * 64}\n"}
        return {"message": {"content": "Class I"}, "logprobs": [{"logprob": -0.1}], "done_reason": "stop"}
    monkeypatch.setattr(B.F1, "chiama", chiama)
    monkeypatch.setattr(B.F1, "computer", lambda: {"sistema": "x", "cpu": "x", "ram_gib": 1, "gpu": [], "fascia": "T1"})
    monkeypatch.setattr(B, "testata", lambda compiti: {"banco": "x", "casi": {n: {} for n in compiti}})
    monkeypatch.setattr(B, "SCELTE", tmp_path / "scelte.json")
    monkeypatch.setattr(B, "RISULTATI", tmp_path / "risultati")
    stato["argomenti"] = ["--compiti", "richiami", "--modelli", "p", "--grande", "g", "--dati", str(tmp_path)]
    return stato


def _chat(stato):
    return [c for p, c in stato["chiamate"] if p == "/api/chat"]


def test_riprende_senza_rifare_e_rifiuta_pesi_cambiati(banco, capsys):
    assert B.main(["sviluppo", *banco["argomenti"]]) == 0
    # piccolo: elenco, simili, confine; grande: anche ragiona. Due casi ciascuno.
    assert len(_chat(banco)) == 14
    assert sum(c["think"] for c in _chat(banco)) == 2 and all(c["model"] == "g" for c in _chat(banco) if c["think"])
    assert B.main(["sviluppo", *banco["argomenti"]]) == 0
    assert len(_chat(banco)) == 14
    banco["sha"] = "c" * 64
    assert B.main(["sviluppo", *banco["argomenti"]]) == 2
    assert "pesi diversi" in capsys.readouterr().err


def test_la_prova_chiede_le_scelte_e_non_accetta_scorciatoie(banco, capsys):
    assert B.main(["prova", *banco["argomenti"]]) == 2
    assert "scelte congelate" in capsys.readouterr().err
    B.SCELTE.write_text("{}", encoding="utf-8")
    assert B.main(["prova", "--limite", "1", *banco["argomenti"]]) == 2
    assert not _chat(banco)


def test_il_modello_non_vede_mai_la_risposta_giusta_del_caso(banco):
    c = B.carica("richiami", Path(banco["argomenti"][-1]))
    m = B.Memoria(c["memoria"])
    x = c["prova"][0]
    for b in B.bracci(c["chiuso"], True):
        msg = B.messaggi(c, x["testo"], b, m, m.cerca(x["testo"], B.CANDIDATI), ["Class I", "Class II"])
        assert msg[1]["content"].endswith(x["testo"])
        assert ("Cases labelled" in msg[1]["content"] or "=>" in msg[1]["content"]) == (b in B.CON_MEMORIA)
