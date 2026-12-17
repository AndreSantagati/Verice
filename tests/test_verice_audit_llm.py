"""Fase 3B: test TDD per LLM Recorder locale (`registratore_llm.py`), endpoint `/api/audit/llm`,
hook non bloccante in `motori.py` e modularità di `server.py` / `src/verice/rotte/`."""
import ast
import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from verice import motori
from verice.registratore_llm import MAX_VOCI, RegistratoreLLM, maschera_testo_audit
from verice.server import crea_app

OLLAMA = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["qwen3.5:4b"])
GITHUB = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
OPENAI_KEY = "sk-" + "live1234567890abcdefghij1234567890"
EMAIL = "mario.rossi@esempio.invalid"
URL_CRED = "https://admin:SuperSegreta99@db.interno.local/api?token=TokSegreto42"


def _app_client(tmp_path):
    app = crea_app(
        tmp_path / "dati",
        scopri_motori=lambda: [OLLAMA],
        docker=False,
        rileva_hardware=lambda: {
            "sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 16.0,
            "ram_libera_gib": 8.0, "gpu": [], "memoria_unificata": False, "disco_libero_gib": 100.0,
        },
        info=lambda m, n: {},
        rileva_kv=lambda: {"tipo": "f16"},
    )
    return app, TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


# ── 1. CRUD, filtri, riepilogo e svuota ──────────────────────────────────────

def test_registratore_crud_filtri_riepilogo_e_svuota(tmp_path):
    reg = RegistratoreLLM(tmp_path)
    assert reg.elenco() == []
    assert reg.riepilogo()["totale_chiamate"] == 0

    assert reg.registra({
        "origine": "chat", "motore": "ollama", "modello": "qwen3.5:4b", "esito": "ok",
        "durata_ms": 500.0, "prompt_tokens": 120, "eval_tokens": 60, "tok_s": 40.0,
        "schema_vincolato": False, "schema_fallback": False, "anteprima": "prima risposta",
    }) is True
    assert reg.registra({
        "origine": "sintesi_vincolata", "motore": "openai", "modello": "qwen3.5:9b", "esito": "errore",
        "durata_ms": 900.0, "prompt_tokens": 200, "eval_tokens": 20, "tok_s": 20.0,
        "schema_vincolato": True, "schema_fallback": True,
        "confidenza_media": 0.45, "confidenza_bassa": True,
        "avvisi": ["troncato"], "anteprima": "errore timeout",
    }) is True

    voci = reg.elenco()
    assert [v["modello"] for v in voci] == ["qwen3.5:9b", "qwen3.5:4b"]   # id DESC
    assert len(reg.elenco(modello="qwen3.5:4b")) == 1
    assert len(reg.elenco(origine="sintesi_vincolata")) == 1
    assert voci[0]["schema_vincolato"] is True and voci[0]["schema_fallback"] is True
    assert voci[0]["confidenza_bassa"] is True and voci[0]["avvisi"] == ["troncato"]

    riep = reg.riepilogo()
    assert riep["totale_chiamate"] == 2
    assert riep["prompt_tokens_totali"] == 320 and riep["eval_tokens_totali"] == 80
    assert riep["errori"] == 1
    assert riep["tok_s_medio"] == pytest.approx(30.0, abs=0.1)
    assert len(riep["per_modello"]) == 2

    reg.svuota()
    assert reg.elenco() == [] and reg.riepilogo()["totale_chiamate"] == 0


# ── 2. Retention rigida MAX_VOCI = 500 ───────────────────────────────────────

def test_retention_rigida_a_500_voci(tmp_path):
    assert MAX_VOCI == 500
    reg = RegistratoreLLM(tmp_path)
    for i in range(520):
        reg.registra({
            "origine": "chat", "motore": "ollama", "modello": "qwen3.5:4b", "esito": "ok",
            "anteprima": f"voce-{i}",
        })
    tutte = reg.elenco(limite=600)
    assert len(tutte) == 500
    assert tutte[0]["anteprima_mascherata"] == "voce-519"
    assert tutte[-1]["anteprima_mascherata"] == "voce-20"
    assert reg.riepilogo()["totale_chiamate"] == 500


# ── 3. Mascheramento segreti end-to-end ──────────────────────────────────────

def test_mascheramento_segreti_nel_db_e_nell_api(tmp_path):
    app, client = _app_client(tmp_path)
    reg = app.state.registratore_llm
    testo_segreto = f"Bearer {GITHUB} key={OPENAI_KEY} password=Segreta123 email {EMAIL} url {URL_CRED}"
    pulito = maschera_testo_audit(testo_segreto)
    for segreto in (GITHUB, OPENAI_KEY, "Segreta123", EMAIL, "SuperSegreta99", "TokSegreto42"):
        assert segreto not in pulito

    reg.registra({
        "origine": "chat", "motore": "ollama", "modello": "qwen3.5:4b", "esito": "ok",
        "anteprima": testo_segreto,
        "avvisi": [f"errore su {URL_CRED} con {OPENAI_KEY}"],
        "sha256_prompt": "a" * 64,
    })

    # Controllo diretto byte-per-byte sul file SQLite
    db_bytes = (tmp_path / "dati" / "audit_llm.sqlite").read_bytes().decode("latin1")
    r = client.get("/api/audit/llm?limite=10")
    assert r.status_code == 200
    for dove in (db_bytes, r.text):
        for segreto in (GITHUB, OPENAI_KEY, "Segreta123", EMAIL, "SuperSegreta99", "TokSegreto42"):
            assert segreto not in dove


# ── 4. Resilienza: errori I/O sul DB non bloccano mai chat_stream ────────────

def test_errore_io_audit_non_interrompe_mai_generazione_llm(tmp_path, monkeypatch):
    # Cartella non scrivibile (file al posto della directory)
    blocco = tmp_path / "blocco"
    blocco.write_text("non e una cartella", encoding="utf-8")
    reg = RegistratoreLLM(blocco)
    assert reg.registra({"modello": "m", "esito": "ok"}) is False

    monkeypatch.setattr(motori, "REGISTRATORE_LLM", reg)

    def handler(req: httpx.Request) -> httpx.Response:
        corpo = (
            json.dumps({"message": {"role": "assistant", "content": "ciao"}, "done": False}) + "\n"
            + json.dumps({"message": {"role": "assistant", "content": ""}, "done": True,
                          "done_reason": "stop", "prompt_eval_count": 10, "eval_count": 5}) + "\n"
        )
        return httpx.Response(200, text=corpo)

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        testo, fine = motori.chat_completa(OLLAMA, "qwen3.5:4b", [{"role": "user", "content": "x"}], client=c)
    assert testo == "ciao" and fine["motivo"] == "stop"


def test_hook_motori_registra_automaticamente_in_audit(tmp_path, monkeypatch):
    reg = RegistratoreLLM(tmp_path)
    monkeypatch.setattr(motori, "REGISTRATORE_LLM", reg)

    def handler(req: httpx.Request) -> httpx.Response:
        corpo = (
            json.dumps({"message": {"role": "assistant", "content": f"esito token {GITHUB}"}, "done": False}) + "\n"
            + json.dumps({"message": {"role": "assistant", "content": ""}, "done": True,
                          "done_reason": "stop", "prompt_eval_count": 42, "eval_count": 12,
                          "eval_duration": 200_000_000, "total_duration": 300_000_000}) + "\n"
        )
        return httpx.Response(200, text=corpo)

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        testo, _ = motori.chat_completa(OLLAMA, "qwen3.5:4b", [{"role": "user", "content": "saluto segreto"}], client=c)
    assert GITHUB in testo
    voci = reg.elenco()
    assert len(voci) == 1
    assert voci[0]["modello"] == "qwen3.5:4b" and voci[0]["prompt_tokens"] == 42 and voci[0]["eval_tokens"] == 12
    assert len(voci[0]["sha256_prompt"]) == 64
    assert GITHUB not in voci[0]["anteprima_mascherata"]
    assert "saluto segreto" not in json.dumps(voci[0])   # il testo grezzo del prompt non è mai salvato


# ── 5. Endpoint GET / DELETE /api/audit/llm e protezione mutazioni ───────────

def test_endpoint_audit_llm_e_protezione_header(tmp_path):
    app, client = _app_client(tmp_path)
    app.state.registratore_llm.registra({
        "origine": "chat", "motore": "ollama", "modello": "qwen3.5:4b", "esito": "ok",
        "durata_ms": 250.0, "prompt_tokens": 50, "eval_tokens": 25, "tok_s": 50.0,
        "anteprima": "ok",
    })
    # Senza header X-Verice -> 403
    client_senza = TestClient(app, base_url="http://127.0.0.1:7870")
    assert client_senza.get("/api/audit/llm").status_code == 403
    assert client_senza.delete("/api/audit/llm").status_code == 403

    r_get = client.get("/api/audit/llm?limite=20&modello=qwen3.5:4b")
    assert r_get.status_code == 200
    dati = r_get.json()
    assert len(dati["voci"]) == 1 and dati["riepilogo"]["totale_chiamate"] == 1

    r_del = client.delete("/api/audit/llm")
    assert r_del.status_code == 200 and r_del.json() == {"ok": True}
    assert client.get("/api/audit/llm").json()["voci"] == []


# ── 6. Guardia di modularità, isolamento layer e compatibilità Python 3.11+ ──

def test_modularita_server_rotte_python_311_e_zero_import_vestiti():
    radice = Path(__file__).resolve().parents[1] / "src" / "verice"
    righe_server = len((radice / "server.py").read_text(encoding="utf-8").splitlines())
    assert righe_server < 600, f"server.py ha ancora {righe_server} righe (atteso < 600)"

    cartella_rotte = radice / "rotte"
    moduli_rotte = sorted(cartella_rotte.glob("*.py"))
    assert len(moduli_rotte) >= 5, f"pochi moduli in rotte/: {[p.name for p in moduli_rotte]}"

    da_controllare = [radice / "server.py", radice / "registratore_llm.py", radice / "motori.py", *moduli_rotte]
    for p in da_controllare:
        src = p.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(p), feature_version=(3, 11))
        for n in ast.walk(tree):
            nomi = (
                [a.name for a in n.names] if isinstance(n, ast.Import)
                else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
            )
            for m in nomi:
                pulito = m.removeprefix("verice.")
                assert not ((pulito + ".").startswith("vestiti.") and pulito != "vestiti"), (
                    f"Il nucleo {p.name} importa un vestito: {m}"
                )
