"""Tests for Verice v0.3 bilingual localization (en default + it parity)."""
from fastapi.testclient import TestClient

from verice import i18n, motori
from verice.server import crea_app


def _client(tmp_path):
    m = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["qwen3.5:4b"])
    app = crea_app(
        tmp_path / "dati",
        scopri_motori=lambda: [m],
        docker=False,
        rileva_hardware=lambda: {
            "sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 16.0, "ram_libera_gib": 8.0,
            "gpu": [], "memoria_unificata": False, "disco_libero_gib": 100.0,
        },
        info=lambda *_: {},
        rileva_kv=lambda: {"tipo": "f16"},
    )
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def test_normalize_locale_and_parity():
    assert i18n.DEFAULT_LOCALE == "en"
    assert i18n.normalize_locale(None) == "en"
    assert i18n.normalize_locale("") == "en"
    assert i18n.normalize_locale("it-IT,it;q=0.9,en-US;q=0.8") == "it"
    assert i18n.normalize_locale("en_US") == "en"
    assert i18n.normalize_locale("fr-FR") == "en"
    assert set(i18n.PROMPTS["en"]) == set(i18n.PROMPTS["it"])
    assert set(i18n.UI_STRINGS["en"]) == set(i18n.UI_STRINGS["it"])


def test_api_i18n_and_settings_locale_persistence(tmp_path):
    c = _client(tmp_path)
    stato = c.get("/api/stato").json()
    assert stato["locale"] == "en"
    assert stato["i18n"]["send"] == "Send"

    r_it = c.get("/api/i18n", params={"locale": "it"}).json()
    assert r_it["locale"] == "it" and r_it["strings"]["send"] == "Invia"

    p = c.patch("/api/impostazioni", json={"locale": "it", "ocr_locale_attivo": True})
    assert p.status_code == 200 and p.json()["locale"] == "it" and p.json()["ocr_locale_attivo"] is True
    assert c.get("/api/stato").json()["locale"] == "it"
    assert c.patch("/api/impostazioni", json={"locale": "de"}).status_code == 400
