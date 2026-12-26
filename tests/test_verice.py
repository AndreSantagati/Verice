"""Test offline di Verice: nessun server di modelli, nessun Docker, nessuna rete."""
import json
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from verice import motori
from verice.vestiti.codice import codice
from verice.vestiti.codice.codice import Candidato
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


# ── codice ────────────────────────────────────────────────────────────────────

RISPOSTA = """Ecco.

```python file=soluzione.py
def somma(a, b):
    return a + b
```

```python file=test_soluzione.py
import unittest
from soluzione import *
class T(unittest.TestCase):
    def test_a(self):
        self.assertEqual(somma(1, 2), 3)
```

Somma due numeri."""


def test_estrai_blocchi():
    c, t, s = codice.estrai_blocchi(RISPOSTA)
    assert "def somma" in c and "class T" in t and "Somma due numeri." in s and "```" not in s


def test_estrai_blocchi_formato_sbagliato():
    assert codice.estrai_blocchi("```python\nprint(1)\n```")[:2] == (None, None)


def _esegui_finto(punteggi):
    """Esito per candidato: il codice contiene 'C<i>'; punteggi[i] = insieme dei test superati."""
    def esegui(file, moduli):
        i = int(file["soluzione.py"].split("C")[1].split()[0])
        tutti = [f"{m}.T.test_{k}" for m in moduli for k in range(2)]
        return {"stato": "completato", "test": {n: {"esito": "passato" if n in punteggi[i] else "fallito"} for n in tutti}}
    return esegui


def test_valutazione_incrociata_e_scelta():
    cands = [Candidato(i, f"# C{i} \n", "t") for i in (1, 2, 3)]
    punteggi = {1: {"test_c1.T.test_0"}, 2: {"test_c1.T.test_0", "test_c2.T.test_0", "test_c3.T.test_0"},
                3: {"test_c1.T.test_0", "test_c2.T.test_0"}}
    codice.valuta_incrociata(cands, _esegui_finto(punteggi))
    assert codice.scegli(cands).indice == 2
    disc = codice.test_discriminanti(cands)
    assert "test_c1.T.test_0" not in disc        # superato da tutti
    assert "test_c1.T.test_1" not in disc        # fallito da tutti
    assert "test_c2.T.test_0" in disc
    assert codice.falliti_propri(cands[1]) == ["test_c2.T.test_1"]


def test_scelta_a_parita_premia_il_primo():
    cands = [Candidato(i, f"# C{i} \n", "t") for i in (1, 2)]
    codice.valuta_incrociata(cands, _esegui_finto({1: set(), 2: set()}))
    assert codice.scegli(cands).indice == 1


def test_risolvi_senza_docker_dichiara_non_verificato(monkeypatch):
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (RISPOSTA, {"motivo": "stop"}))
    ev = list(codice.risolvi(None, "m", "somma", docker=False, triage=False))
    fine = ev[-1]
    assert fine["tipo"] == "risultato" and fine["dettagli"]["verificato"] is False
    assert "Non verificato" in fine["testo"] and "def somma" in fine["testo"]
    assert sum(1 for e in ev if e["tipo"] == "stato") == 1   # un solo candidato senza esecuzione


def test_risolvi_con_esecuzione_sceglie_e_dichiara(monkeypatch):
    risposte = iter([RISPOSTA.replace("return a + b", f"return a + b  # C{i} ") for i in (1, 2, 3)])
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (next(risposte), {"motivo": "stop"}))

    def esegui(file, moduli):
        i = int(file["soluzione.py"].split("# C")[1].split()[0])
        return {"stato": "completato",
                "test": {f"{m}.T.test_a": {"esito": "passato" if i == 2 or m == "test_c2" else "fallito"} for m in moduli}}
    ev = list(codice.risolvi(None, "m", "somma", docker=True, esegui=esegui, triage=False, modalita="approfondita"))
    fine = ev[-1]
    assert fine["dettagli"]["verificato"] and fine["dettagli"]["scelto"] == 2
    assert "supera 3/3" in fine["testo"]


def test_risolvi_nessun_candidato_valido(monkeypatch):
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: ("non so", {"motivo": "stop"}))
    fine = list(codice.risolvi(None, "m", "x", docker=True, esegui=lambda *a: {}))[-1]
    assert fine["dettagli"]["verificato"] is False and "Nessun candidato" in fine["testo"]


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
    # Dal Blocco 1 la pagina carica verice.css e verice.js (e icona e manifest della finestra), ma solo da
    # /static/ (stessa macchina).
    c = _app(tmp_path)
    html = c.get("/").text
    assert "Verice" in html
    riferimenti = re.findall(r'(?:src|href)="([^"]*)"', html)
    assert sorted(riferimenti) == ["/static/icona.svg", "/static/manifest.webmanifest", "/static/verice.css",
                                   "/static/verice.js", "/static/verice_audit_llm.js",
                                   "/static/verice_grafo_sicurezza.js", "/static/verice_markdown.js"]
    tutto = html + "".join(c.get(r).text for r in riferimenti)
    for esterno in ("@import", "cdn.", "googleapis", "url(http", "//fonts."):
        assert esterno not in tutto


@pytest.mark.usefixtures("pacchetti_attivi")
def test_server_stato_e_conversazioni(tmp_path):
    c = _app(tmp_path)
    s = c.get("/api/stato").json()
    assert s["motori"][0]["modelli"] == ["gemma4:12b"] and s["docker"] is False
    conv = c.post("/api/conversazioni", json={"modo": "codice"}).json()
    assert conv["modo"] == "codice"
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


def test_estrai_blocchi_senza_file_riconosce_i_test_da_unittest():
    testo = ("Ecco.\n\n```python\ndef f():\n    return 1\n```\n\n"
             "```python\nimport unittest\nfrom soluzione import f\n```\nFine.")
    c, t, s = codice.estrai_blocchi(testo)
    assert "def f" in c and "import unittest" in t and s.startswith("Ecco.") and "```" not in s


def test_estrai_blocchi_nome_nel_commento_e_due_punti():
    testo = ("```python\n# soluzione.py\ndef g(): pass\n```\n"
             "```python file: test_soluzione.py\nimport unittest\n```")
    c, t, _ = codice.estrai_blocchi(testo)
    assert "def g" in c and "import unittest" in t


def test_un_solo_candidato_non_dichiara_test_sospetti():
    c = Candidato(1, "x = 1\n", "t", esiti={"test_c1.T.test_a": "passato", "test_c1.T.test_b": "fallito"})
    scartato = Candidato(2, errore="fuori formato", spiegazione="risposta grezza")
    testo = codice._formatta(c, [c, scartato], set(), verificato=True)
    assert "forse è sbagliato il test" not in testo
    assert "Candidati scartati: 1" in testo and "fuori formato" in testo
    assert codice._scartati([c, scartato]) == [{"indice": 2, "errore": "fuori formato", "risposta": "risposta grezza"}]



# ── rilievi della revisione di Gemini (4/12) ─────────────────────────────────

def test_server_rifiuta_richieste_da_altri_siti(tmp_path):
    c = _app(tmp_path)
    # Una pagina web può mandare una POST vuota senza preflight: senza l'header dell'app è 403.
    nudo = TestClient(c.app, base_url="http://127.0.0.1:7870")
    assert nudo.post("/api/conversazioni", content=b"").status_code == 403
    assert nudo.get("/api/vestiti").status_code == 403
    assert nudo.get("/api/vestiti/codice/opzioni").status_code == 403
    assert nudo.get("/").status_code == 200            # la pagina resta raggiungibile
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


def test_errore_di_import_dei_test_fa_scattare_la_riparazione():
    c = Candidato(1, "x", "t", esiti={"test_c1": "errore", "test_c2.T.test_a": "passato"})
    assert codice.falliti_propri(c) == ["test_c1"] and codice.da_riparare(c)
    assert codice.da_riparare(Candidato(2, "x", "t"))          # nessun esito


def test_senza_esiti_non_si_dichiara_verificato():
    c = Candidato(1, "x = 1\n", "t", errore="esecuzione: crash")
    testo = codice._formatta(c, [c], set(), verificato=True)
    assert "Non verificato" in testo and "crash" in testo and "0/0" not in testo


def test_riparazione_con_giuria_congelata(monkeypatch):
    risposte = iter([RISPOSTA.replace("return a + b", f"return a + b  # C{i} ") for i in (1, 2, 3)]
                    + [RISPOSTA.replace("return a + b", "return a + b  # C9 ")])
    monkeypatch.setattr(codice, "chat_completa", lambda *a, **k: (next(risposte), {"motivo": "stop"}))
    chiamate = []

    def esegui(file, moduli):
        i = int(file["soluzione.py"].split("# C")[1].split()[0])
        chiamate.append((i, tuple(moduli)))
        # tutti falliscono il proprio test tranne il riparato (C9), che supera tutto
        return {"stato": "completato", "test": {f"{m}.T.test_a": {"esito": "passato" if i == 9 else "fallito"}
                                                for m in moduli}}
    fine = list(codice.risolvi(None, "m", "somma", docker=True, esegui=esegui, triage=False,
                               modalita="approfondita"))[-1]
    assert fine["dettagli"]["scelto"] == 10                     # il riparato (indice 1*10)
    ultima = chiamate[-1]
    assert ultima[0] == 9 and ultima[1] == ("test_c1", "test_c2", "test_c3")   # solo i test originali
    assert len(chiamate) == 4                                   # gli originali non si rieseguono


def test_estrai_blocchi_nome_tra_virgolette_e_backtick_nel_codice():
    testo = ('```python file="soluzione.py"\nTRE = "```"\ndef f(): return TRE\n```\n'
             "```python file='test_soluzione.py'\nimport unittest\n```")
    c, t, _ = codice.estrai_blocchi(testo)
    assert 'TRE = "```"' in c and "def f" in c and "import unittest" in t


def test_porta_libera_salta_quella_occupata():
    import socket
    from verice.__main__ import porta_libera
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        occupata = s.getsockname()[1]
        assert porta_libera(occupata) != occupata


def test_etichetta_dentro_il_blocco_come_prima_riga():
    # Formato visto dal vivo il 4/12 con gemma4 12B.
    testo = ("Spiegazione.\n\n```\npython file=soluzione.py\nimport re\ndef f(): pass\n```\n\n"
             "```python\npython file=test_soluzione.py\nimport unittest\n```\n")
    c, t, s = codice.estrai_blocchi(testo)
    assert c.startswith("import re") and "python file" not in c
    assert t.startswith("import unittest") and s == "Spiegazione."


def test_prosa_fra_blocchi_nudi_non_diventa_codice():
    testo = "```python\nA = 1\n```\nprosa in mezzo\n```\nimport unittest\n```\n"
    c, t, s = codice.estrai_blocchi(testo)
    assert c == "A = 1\n" and t == "import unittest\n" and s == "prosa in mezzo"


def test_blocchi_di_altri_linguaggi_ignorati():
    testo = ("```bash\npython -m unittest\n```\n```python file=soluzione.py\nx = 1\n```\n"
             "```python file=test_soluzione.py\nimport unittest\n```")
    c, t, _ = codice.estrai_blocchi(testo)
    assert c == "x = 1\n" and t == "import unittest\n"


def test_nessun_test_caricato_non_e_verificato():
    c = Candidato(1, "x = 1\n", "t", esiti={"test_c1": "errore", "test_c2": "errore"},
                  errori_import={"test_c1": "Traceback...\nSyntaxError: invalid syntax"})
    testo = codice._formatta(c, [c], set(), verificato=True)
    assert "Non verificato" in testo and "SyntaxError: invalid syntax" in testo and "supera" not in testo
