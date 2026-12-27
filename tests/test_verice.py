"""Test offline di Verice: nessun server di modelli, nessun Docker, nessuna rete."""
import json
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from verice import motori
from verice.conversazioni import Archivio, titolo_da
from verice.locale import URLNonLocaleError, cartella_dati, e_locale, verifica_locale
from verice.server import crea_app


# ── località ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", ["http://localhost:11434", "http://127.0.0.1:1234", "http://127.8.9.1",
                                 "http://[::1]:8080", "http://LOCALHOST"])
def test_url_locali_accettati(url):
    assert e_locale(url)
    assert verifica_locale(url) == url


@pytest.mark.parametrize("url", ["http://192.168.1.10:11434", "https://api.example.com/v1",
                                 "http://localhost.evil.com", "http://0.0.0.0:1234", "file:///etc/passwd",
                                 "", "http://10.0.0.1"])
def test_url_non_locali_rifiutati(url):
    assert not e_locale(url)
    with pytest.raises(URLNonLocaleError):
        verifica_locale(url)


def test_motore_remoto_rifiutato_alla_costruzione():
    with pytest.raises(URLNonLocaleError):
        motori.Motore("openai", "x", "http://example.com")


def test_cartella_dati_per_sistema(tmp_path):
    assert cartella_dati("darwin", {}, tmp_path) == tmp_path / "Library/Application Support/Verice"
    assert cartella_dati("win32", {"APPDATA": str(tmp_path / "R")}, tmp_path) == tmp_path / "R" / "Verice"
    assert cartella_dati("linux", {}, tmp_path) == tmp_path / ".local/share/verice"
    assert cartella_dati("linux", {"XDG_DATA_HOME": str(tmp_path / "x")}, tmp_path) == tmp_path / "x/verice"
    assert cartella_dati("linux", {"VERICE_DATI": str(tmp_path / "p")}, tmp_path) == tmp_path / "p"


# ── conversazioni ─────────────────────────────────────────────────────────────

def test_archivio_ciclo_completo(tmp_path):
    a = Archivio(tmp_path)
    c = a.nuova("codice")
    a.aggiungi(c["id"], "utente", "Scrivi   una funzione\nche ordina")
    a.aggiungi(c["id"], "assistente", "ecco", modello="m")
    letta = a.leggi(c["id"])
    assert letta["titolo"] == "Scrivi una funzione che ordina"
    assert [m["ruolo"] for m in letta["messaggi"]] == ["utente", "assistente"]
    assert letta["messaggi"][1]["modello"] == "m"
    assert a.elenco()[0]["id"] == c["id"]
    a.elimina(c["id"])
    assert a.elenco() == []


def test_archivio_rifiuta_id_non_validi(tmp_path):
    a = Archivio(tmp_path)
    for cattivo in ["../../etc/passwd", "abc", "", "Z" * 32]:
        with pytest.raises(KeyError):
            a.leggi(cattivo)


def test_archivio_ignora_file_corrotti(tmp_path):
    a = Archivio(tmp_path)
    a.nuova()
    (a.cartella / ("0" * 32 + ".json")).write_text("{non json", encoding="utf-8")
    assert len(a.elenco()) == 1


def test_titolo_lungo_troncato():
    assert len(titolo_da("x" * 200)) == 60
    assert titolo_da("   ") == "Nuova conversazione"


# ── motori ────────────────────────────────────────────────────────────────────

def _client(gestore):
    return httpx.Client(transport=httpx.MockTransport(gestore))


def test_scopri_trova_ollama_e_lmstudio_e_toglie_gli_embedding():
    def g(req):
        if req.url.port == 11434 and req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "gemma4:12b"}, {"name": "nomic-embed-text:latest"}]})
        if req.url.port == 1234 and req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3.5-9b"}]})
        raise httpx.ConnectError("spento")
    trovati = motori.scopri(_client(g))
    assert [(m.nome, m.modelli) for m in trovati] == [("Ollama", ["gemma4:12b"]), ("LM Studio", ["qwen3.5-9b"])]


def _ndjson(*righe):
    return "\n".join(json.dumps(r) for r in righe).encode()


def test_stream_ollama_testo_e_fine():
    def g(req):
        corpo = json.loads(req.content)
        assert corpo["think"] is False and corpo["options"]["num_ctx"] >= 4096
        return httpx.Response(200, content=_ndjson(
            {"message": {"content": "Ciao"}, "done": False},
            {"message": {"content": " mondo"}, "done": False},
            {"message": {"content": ""}, "done": True, "done_reason": "stop", "prompt_eval_count": 20, "eval_count": 3}))
    m = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434")
    ev = list(motori.chat_stream(m, "g", [{"role": "user", "content": "ciao"}], client=_client(g)))
    assert "".join(e["testo"] for e in ev if e["tipo"] == "testo") == "Ciao mondo"
    assert ev[-1]["tipo"] == "fine" and ev[-1]["avvisi"] == []


def test_stream_ollama_ritenta_senza_think_se_il_modello_non_lo_supporta():
    chiamate = []

    def g(req):
        corpo = json.loads(req.content)
        chiamate.append("think" in corpo)
        if "think" in corpo:
            return httpx.Response(400, json={"error": "model does not support thinking"})
        return httpx.Response(200, content=_ndjson({"message": {"content": "ok"}, "done": True, "done_reason": "stop"}))
    m = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434")
    testo, fine = motori.chat_completa(m, "g", [{"role": "user", "content": "x"}], client=_client(g))
    assert testo == "ok" and chiamate == [True, False]


def test_stream_ollama_avvisa_su_taglio_e_troncamento():
    lungo = [{"role": "user", "content": "parola " * 4000}]   # 28.000 caratteri: almeno 2.800 token

    def g(req):
        return httpx.Response(200, content=_ndjson(
            {"message": {"content": "parziale"}, "done": True, "done_reason": "length",
             "prompt_eval_count": 100, "eval_count": 50}))
    m = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434")
    _, fine = motori.chat_completa(m, "g", lungo, client=_client(g), max_token=50)
    assert len(fine["avvisi"]) == 2
    assert "troncata" in fine["avvisi"][0] and "tagliata" in fine["avvisi"][1]


def test_stream_ollama_flusso_interrotto_dichiarato():
    def g(req):
        return httpx.Response(200, content=_ndjson({"message": {"content": "a metà"}, "done": False}))
    m = motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434")
    testo, fine = motori.chat_completa(m, "g", [{"role": "user", "content": "x"}], client=_client(g))
    assert testo == "a metà" and fine["motivo"] == "interrotta" and fine["avvisi"]


def test_stream_openai_sse_con_usage():
    righe = [{"choices": [{"delta": {"content": "Sì"}}]},
             {"choices": [{"delta": {}, "finish_reason": "length"}]},
             {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 1}}]
    corpo = "".join(f"data: {json.dumps(r)}\n\n" for r in righe) + "data: [DONE]\n\n"

    def g(req):
        return httpx.Response(200, content=corpo.encode())
    m = motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234")
    testo, fine = motori.chat_completa(m, "q", [{"role": "user", "content": "x"}], client=_client(g), max_token=1)
    assert testo == "Sì" and fine["token_letti"] == 9 and any("tagliata" in a for a in fine["avvisi"])


def test_finestra_rispetta_tetto_e_minimo():
    assert motori.finestra_per([{"role": "user", "content": "ciao"}], 512, 32768) == motori.FINESTRA_MIN
    assert motori.finestra_per([{"role": "user", "content": "x" * 1_000_000}], 4096, 32768) == 32768


# ── server ────────────────────────────────────────────────────────────────────

def _app(tmp_path):
    finto = [motori.Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:12b"])]
    return TestClient(crea_app(tmp_path, scopri_motori=lambda: finto, docker=False), base_url="http://127.0.0.1:7870",
                      headers={"X-Verice": "1"})


def test_server_rifiuta_host_non_locale(tmp_path):
    c = _app(tmp_path)
    assert c.get("/api/stato", headers={"host": "evil.example.com"}).status_code == 403
    assert c.get("/api/stato").status_code == 200


def test_server_pagina_senza_risorse_esterne(tmp_path):
    c = _app(tmp_path)
    html = c.get("/").text
    assert "Verice" in html
    riferimenti = re.findall(r'(?:src|href)="([^"]*)"', html)
    assert all(r.startswith("/static/") for r in riferimenti)
    tutto = html + "".join(c.get(r).text for r in riferimenti)
    for esterno in ("@import", "cdn.", "googleapis", "url(http", "//fonts."):
        assert esterno not in tutto


def test_server_stato_e_conversazioni(tmp_path):
    c = _app(tmp_path)
    s = c.get("/api/stato").json()
    assert s["motori"][0]["modelli"] == ["gemma4:12b"] and s["docker"] is False
    conv = c.post("/api/conversazioni", json={"modo": "vuln_scanner"}).json()
    assert conv["modo"] == "vuln_scanner"
    assert c.get(f"/api/conversazioni/{conv['id']}").json()["id"] == conv["id"]
    assert c.get("/api/conversazioni/zzz").status_code == 404
    assert c.delete(f"/api/conversazioni/{conv['id']}").json() == {"ok": True}


def test_server_chat_in_streaming_e_salvataggio(tmp_path, monkeypatch):
    from verice import server

    def finto_stream(motore, modello, messaggi, **kw):
        assert messaggi[0]["role"] == "system" and messaggi[-1]["content"] == "ciao"
        yield {"tipo": "testo", "testo": "Ciao!"}
        yield {"tipo": "fine", "motivo": "stop", "avvisi": []}
    monkeypatch.setattr(server, "chat_stream", finto_stream)
    c = _app(tmp_path)
    conv = c.post("/api/conversazioni", json={}).json()
    r = c.post("/api/chat", json={"conversazione": conv["id"], "testo": "ciao", "modo": "chat",
                                  "motore_tipo": "ollama", "motore_url": "http://127.0.0.1:11434", "modello": "g"})
    eventi = [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")]
    assert [e["tipo"] for e in eventi] == ["testo", "fine"]
    messaggi = c.get(f"/api/conversazioni/{conv['id']}").json()["messaggi"]
    assert [(m["ruolo"], m["testo"]) for m in messaggi] == [("utente", "ciao"), ("assistente", "Ciao!")]


def test_server_chat_rifiuta_motore_remoto(tmp_path):
    c = _app(tmp_path)
    conv = c.post("/api/conversazioni", json={}).json()
    r = c.post("/api/chat", json={"conversazione": conv["id"], "testo": "x", "modo": "chat",
                                  "motore_tipo": "openai", "motore_url": "https://api.example.com", "modello": "g"})
    assert r.status_code == 400 and "non locale" in r.json()["detail"]
    assert c.get(f"/api/conversazioni/{conv['id']}").json()["messaggi"] == []


def test_server_errore_del_modello_mostrato_e_salvato(tmp_path, monkeypatch):
    from verice import server

    def rotto(*a, **k):
        raise RuntimeError("Ollama: modello inesistente")
        yield  # pragma: no cover
    monkeypatch.setattr(server, "chat_stream", rotto)
    c = _app(tmp_path)
    conv = c.post("/api/conversazioni", json={}).json()
    r = c.post("/api/chat", json={"conversazione": conv["id"], "testo": "x", "modo": "chat",
                                  "motore_tipo": "ollama", "motore_url": "http://127.0.0.1:11434", "modello": "g"})
    assert "modello inesistente" in r.text
    ultimo = c.get(f"/api/conversazioni/{conv['id']}").json()["messaggi"][-1]
    assert ultimo["ruolo"] == "assistente" and "modello inesistente" in ultimo["errore"]


def test_server_rifiuta_richieste_da_altri_siti(tmp_path):
    c = _app(tmp_path)
    nudo = TestClient(c.app, base_url="http://127.0.0.1:7870")
    assert nudo.post("/api/conversazioni", content=b"").status_code == 403
    assert nudo.get("/api/vestiti").status_code == 403
    assert nudo.get("/api/vestiti/grc/opzioni").status_code == 403
    assert nudo.get("/").status_code == 200
    assert c.post("/api/conversazioni", json={}, headers={"origin": "https://evil.example"}).status_code == 403
    assert c.get("/api/stato", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert c.get("/api/stato", headers={"origin": "http://127.0.0.1:7870", "sec-fetch-site": "same-origin"}).status_code == 200
    for host in ("evil.com@localhost", "localhost.evil.com", "127.0.0.1:7870/x", "evil.com"):
        assert c.get("/api/stato", headers={"host": host}).status_code == 403


def test_url_con_credenziali_o_schema_strano_non_e_locale():
    assert not e_locale("http://evil.com@localhost:11434")
    assert not e_locale("ftp://127.0.0.1")


def test_client_ignora_il_proxy_di_sistema(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:8080")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.example:8080")
    c = motori._client_locale(1)
    assert c._transport_for_url(httpx.URL("http://127.0.0.1:11434/api/chat")) is c._transport


def test_stream_openai_interrotto_keepalive_ed_errore():
    m = motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234")
    interrotto = 'data: \n\ndata: {"choices": [{"delta": {"content": "a met\\u00e0"}}]}\n\n'
    _, fine = motori.chat_completa(m, "q", [{"role": "user", "content": "x"}],
                                   client=_client(lambda r: httpx.Response(200, content=interrotto.encode())))
    assert fine["motivo"] == "interrotta" and fine["avvisi"]
    errore = 'data: {"error": {"message": "modello non caricato"}}\n\n'
    with pytest.raises(RuntimeError, match="modello non caricato"):
        motori.chat_completa(m, "q", [{"role": "user", "content": "x"}],
                             client=_client(lambda r: httpx.Response(200, content=errore.encode())))


def test_porta_libera_salta_quella_occupata():
    import socket
    from verice.__main__ import porta_libera
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        occupata = s.getsockname()[1]
        assert porta_libera(occupata) != occupata
