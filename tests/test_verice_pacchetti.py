"""Optional packs: everything stays on until the user chooses; a pack that is off cannot be used by any route.
Offline: no model, no Docker."""
import argparse
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from verice import motori
from verice import vestiti as V
from verice.__main__ import pacchetti_da_opzione
from verice.conversazioni import Archivio
from verice.impostazioni import PREDEFINITE, Impostazioni
from verice.server import crea_app

STATICI = Path(__file__).resolve().parents[1] / "src" / "verice" / "static"
E4B = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:e4b"], {"gemma4:e4b": 9 * 2 ** 30})


def _app(tmp_path):
    hw = {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 32.0, "ram_libera_gib": 16.0,
          "gpu": [{"nome": "NVIDIA GeForce RTX", "vram_gib": 8.0, "vram_libera_gib": 8.0, "fonte": "nvidia-smi"}],
          "memoria_unificata": False, "disco_libero_gib": 100.0}
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [E4B], docker=False, rileva_hardware=lambda: hw,
                   info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"})
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def _visibili(c):
    return [v["id"] for v in c.get("/api/vestiti").json()["vestiti"]]


def _spento(r):
    assert r.status_code == 409, (r.status_code, r.text)
    assert "Vulnerability Scanner" in r.json()["detail"] and "«Pacchetti»" in r.json()["detail"]


def test_every_optional_pack_has_its_setting_and_its_texts():
    testi = (STATICI / "verice_i18n.js").read_text(encoding="utf-8")
    chiavi = {k for k in PREDEFINITE if k.startswith("pacchetto_")}
    assert chiavi == {f"pacchetto_{p}_attivo" for p in V.PACCHETTI_OPZIONALI}
    for p in V.PACCHETTI_OPZIONALI:
        for chiave in (f"pack_{p}", f"pack_{p}_desc"):
            assert len(re.findall(rf"^\s+{chiave}: ", testi, re.M)) == 2, chiave      # English and Italian


def test_nothing_disappears_before_the_choice_and_the_choice_is_remembered(tmp_path):
    c = _app(tmp_path)
    d = c.get("/api/vestiti").json()
    assert _visibili(c) == ["chat", "grc", "vuln_scanner"] and d["spenti"] == []
    assert d["avviso_pacchetti"] == {"pacchetti": ["sicurezza"]}
    assert c.patch("/api/impostazioni", json={"locale": "it"}).status_code == 200
    assert c.get("/api/vestiti").json()["avviso_pacchetti"]                       # another setting is not a choice
    assert c.patch("/api/impostazioni", json={"pacchetto_sicurezza_attivo": False}).status_code == 200
    for app in (c, _app(tmp_path)):                                               # at once, and after a restart
        d = app.get("/api/vestiti").json()
        assert _visibili(app) == ["chat", "grc"] and d["avviso_pacchetti"] is None
        assert [(x["id"], x["pacchetto"]) for x in d["spenti"]] == [("vuln_scanner", "sicurezza")]
    c.patch("/api/impostazioni", json={"pacchetto_sicurezza_attivo": True})
    assert "vuln_scanner" in _visibili(c)


def test_a_pack_that_is_off_is_refused_by_every_route(tmp_path):
    c = _app(tmp_path)
    assert c.get("/api/sicurezza/motori").status_code == 200                      # the answer is now cached
    c.patch("/api/impostazioni", json={"pacchetto_sicurezza_attivo": False})
    _spento(c.get("/api/sicurezza/motori"))
    _spento(c.get("/api/vestiti/vuln_scanner/opzioni"))
    _spento(c.post("/api/conversazioni", json={"modo": "vuln_scanner"}))
    cid = c.post("/api/conversazioni", json={"modo": "chat"}).json()["id"]
    _spento(c.post("/api/chat", json={"conversazione": cid, "testo": "x", "modo": "vuln_scanner"}))
    assert c.get(f"/api/conversazioni/{cid}").json()["messaggi"] == []


def test_a_conversation_of_a_pack_that_is_off_is_read_only(tmp_path):
    a = Archivio(tmp_path / "dati")
    cid = a.nuova("vuln_scanner")["id"]
    a.aggiungi(cid, "utente", "domanda", modo="vuln_scanner")
    c = _app(tmp_path)
    c.patch("/api/impostazioni", json={"pacchetto_sicurezza_attivo": False})
    assert len(c.get(f"/api/conversazioni/{cid}").json()["messaggi"]) == 1
    for modo in ("vuln_scanner", "chat"):                                         # not even going through the Chat
        _spento(c.post("/api/chat", json={"conversazione": cid, "testo": "x", "modo": modo}))
    assert c.patch(f"/api/conversazioni/{cid}", json={"titolo": "Altro"}).status_code == 200
    assert c.delete(f"/api/conversazioni/{cid}").status_code == 200


def test_settings_accept_only_known_packs_and_booleans(tmp_path):
    c = _app(tmp_path)
    assert c.patch("/api/impostazioni", json={"pacchetto_sicurezza_attivo": "no"}).status_code == 400
    assert c.patch("/api/impostazioni", json={"pacchetto_giochi_attivo": True}).status_code == 400
    (tmp_path / "dati" / "impostazioni.json").write_text(json.dumps({"pacchetto_sicurezza_attivo": 0}), encoding="utf-8")
    assert "vuln_scanner" in _visibili(c)
    assert Impostazioni(tmp_path / "altro").pacchetto_attivo("inesistente") is False


@pytest.mark.parametrize("testo,attesi", [("security", {"sicurezza"}), ("sicurezza", {"sicurezza"}), ("ALL", {"sicurezza"}),
                                          ("none", set()), (" security , ", {"sicurezza"})])
def test_packs_option(tmp_path, testo, attesi):
    accesi = pacchetti_da_opzione(testo)
    assert accesi == attesi
    imp = Impostazioni(tmp_path)
    imp.scegli_pacchetti(accesi, V.PACCHETTI_OPZIONALI)
    assert imp.pacchetto_attivo("sicurezza") is bool(attesi) and imp.leggi()["pacchetti_scelti"] is True


@pytest.mark.parametrize("testo", ["", ",", "games", "none,security", "all,none"])
def test_packs_option_refuses_what_it_does_not_know(testo):
    with pytest.raises(argparse.ArgumentTypeError):
        pacchetti_da_opzione(testo)
