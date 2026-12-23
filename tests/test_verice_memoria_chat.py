"""Compressione scorrevole (rolling summary) per la sola modalità Chat di Verice.

Tutto offline: `chat_stream` e il server di modelli sono simulati.
"""
import json
from pathlib import Path

from fastapi.testclient import TestClient

from verice import memoria_chat as MC
from verice import motori, server
from verice import vestiti as V
from verice.conversazioni import Archivio
from verice.server import crea_app

URL = "http://127.0.0.1:11434"
OLLAMA = motori.Motore("ollama", "Ollama", URL, ["gemma4:e4b"])
LMSTUDIO = motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234", ["qwen3.5:9b"])


def _hw():
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 32.0, "ram_libera_gib": 16.0, "gpu": [],
            "memoria_unificata": False, "disco_libero_gib": 100.0}


def _app(tmp_path, motori_trovati=(OLLAMA,), cartella_vestiti=V.CARTELLA_INTERNI):
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: list(motori_trovati), docker=False,
                   rileva_hardware=_hw, info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"},
                   cartella_vestiti=cartella_vestiti)
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def _eventi(r):
    return [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")]


def _popola_chat(archivio: Archivio, cid: str, quanti: int, lunghezza: int = 1500, prefisso: str = "msg"):
    for i in range(quanti):
        ruolo = "utente" if i % 2 == 0 else "assistente"
        archivio.aggiungi(cid, ruolo, f"{prefisso} {i:02d}: " + ("parola " * (lunghezza // 7)))


# ── 1. chat breve: nessuna sintesi ─────────────────────────────────────────────

def test_chat_breve_nessuna_sintesi(tmp_path, monkeypatch):
    chiamate = []

    def finto(motore, modello, messaggi, **kw):
        chiamate.append({"messaggi": messaggi, **kw})
        yield {"tipo": "testo", "testo": "Risposta breve."}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    _popola_chat(Archivio(tmp_path / "dati"), cid, 4, lunghezza=100)

    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "ciao"}))
    assert len(chiamate) == 1
    assert chiamate[0]["finestra"] == 8192
    assert ev[-1]["finestra"] == 8192 and ev[-1]["avvisi"] == []
    conv = c.get(f"/api/conversazioni/{cid}").json()
    assert conv["messaggi"][-1]["num_ctx"] == 8192
    assert "riassunto" not in conv


# ── 2. chat lunga oltre 8k: compressione a blocchi e permanenza a 8192 ────────

def test_chat_lunga_oltre_8k_comprime_a_blocchi_e_resta_a_8192(tmp_path, monkeypatch):
    chiamate = []

    def finto(motore, modello, messaggi, **kw):
        chiamate.append({"messaggi": messaggi, **kw})
        if kw.get("max_token") == MC.MAX_TOKEN_RIASSUNTO:
            yield {"tipo": "testo", "testo": "- Obiettivo: migrare `src/app.py`.\n- Errore `KeyError` risolto."}
            yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}
            return
        yield {"tipo": "testo", "testo": "Ecco la risposta finale."}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    archivio = Archivio(tmp_path / "dati")
    # 10 messaggi * ~1500 char ≈ 5300 token prudenti + 2048 margine > 6144 (75% di 8192)
    _popola_chat(archivio, cid, 10, lunghezza=1500)

    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "E adesso?"}))
    assert len(chiamate) == 2

    sintesi, chat_call = chiamate
    assert sintesi["finestra"] == 8192
    assert sintesi["temperatura"] == 0.0
    assert sintesi["max_token"] == MC.MAX_TOKEN_RIASSUNTO
    assert "msg 00:" in sintesi["messaggi"][1]["content"] and "msg 03:" in sintesi["messaggi"][1]["content"]
    assert "msg 04:" not in sintesi["messaggi"][1]["content"]

    assert any(e["tipo"] == "stato" and "Sintetizzo" in e["testo"] for e in ev)
    assert chat_call["finestra"] == 8192
    assert ev[-1]["finestra"] == 8192

    inviati = chat_call["messaggi"]
    assert inviati[0]["role"] == "system"
    assert "migrare `src/app.py`" in inviati[0]["content"]
    assert [m["content"].split(":", 1)[0] for m in inviati[1:-1]] == [f"msg {i:02d}" for i in range(4, 10)]
    assert inviati[-1] == {"role": "user", "content": "E adesso?"}

    conv = c.get(f"/api/conversazioni/{cid}").json()
    assert conv["riassunto"]["messaggi_coperti"] == 4
    assert "migrare `src/app.py`" in conv["riassunto"]["testo"]
    assert len(conv["messaggi"]) == 12        # nessun messaggio originale cancellato


# ── 3 e 4. turno successivo (prefisso identico) + aggiornamento incrementale ───

def test_turno_successivo_mantiene_prefisso_identico(tmp_path, monkeypatch):
    chiamate = []

    def finto(motore, modello, messaggi, **kw):
        chiamate.append({"messaggi": messaggi, **kw})
        if kw.get("max_token") == MC.MAX_TOKEN_RIASSUNTO:
            yield {"tipo": "testo", "testo": "- Fatto iniziale accertato."}
            yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}
            return
        yield {"tipo": "testo", "testo": "Ok."}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    _popola_chat(Archivio(tmp_path / "dati"), cid, 10, lunghezza=1500)

    _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "Turno 1"}))
    sistema_1 = chiamate[1]["messaggi"][0]["content"]

    chiamate.clear()
    # Ora ci sono 12 messaggi: coperti=4, recenti=6 → solo 2 nuovi vecchi (< 4): niente sintesi!
    _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "Turno 2"}))
    assert len(chiamate) == 1
    assert chiamate[0]["messaggi"][0]["content"] == sistema_1
    assert chiamate[0]["finestra"] == 8192


def test_aggiornamento_incrementale_seconda_compressione(tmp_path, monkeypatch):
    chiamate = []

    def finto(motore, modello, messaggi, **kw):
        chiamate.append({"messaggi": messaggi, **kw})
        if kw.get("max_token") == MC.MAX_TOKEN_RIASSUNTO:
            if "Sintesi 1" in messaggi[1]["content"]:
                yield {"tipo": "testo", "testo": "Sintesi 2 aggiornata."}
            else:
                yield {"tipo": "testo", "testo": "Sintesi 1."}
            yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}
            return
        yield {"tipo": "testo", "testo": "Risposta."}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    archivio = Archivio(tmp_path / "dati")
    _popola_chat(archivio, cid, 10, lunghezza=1500)
    _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "T1"}))
    # Aggiungiamo altre 2 coppie (12 + 2 = 14 messaggi → 4 nuovi vecchi da comprimere: 4..7)
    _popola_chat(archivio, cid, 2, lunghezza=1500, prefisso="extra")

    chiamate.clear()
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "T2"}))
    assert len(chiamate) == 2
    sintesi_2 = chiamate[0]["messaggi"][1]["content"]
    assert "Sintesi 1." in sintesi_2
    assert "msg 04:" in sintesi_2 and "msg 07:" in sintesi_2
    assert "msg 00:" not in sintesi_2 and "msg 08:" not in sintesi_2
    assert ev[-1]["finestra"] == 8192
    conv = c.get(f"/api/conversazioni/{cid}").json()
    assert conv["messaggi"][-1]["num_ctx"] == 8192
    assert conv["riassunto"] == {"testo": "Sintesi 2 aggiornata.", "messaggi_coperti": 8}


# ── 5 e 6. strip <think>, tetto caratteri e blocco enorme spezzato ────────────

def test_strip_think_e_tetto_caratteri_nella_sintesi():
    assert MC.pulisci_riassunto("<think>ragionamento</think>\nSintesi pulita.") == "Sintesi pulita."
    assert MC.pulisci_riassunto("<thinking>bozza</thinking>  Punto A") == "Punto A"
    assert MC.pulisci_riassunto("ragionamento</think>Punto B") == "Punto B"
    assert MC.pulisci_riassunto("<think>tag non chiuso") == ""
    assert MC.pulisci_riassunto("<think>solo pensiero</think>") == ""
    lungo = "A" * (MC.MAX_CARATTERI_RIASSUNTO + 500)
    pulito = MC.pulisci_riassunto(lungo)
    assert len(pulito) <= MC.MAX_CARATTERI_RIASSUNTO and pulito.endswith("…")


def test_blocco_enorme_spezzato_entro_finestra_sintesi():
    chiamate = []

    def finto_chiama(motore, modello, messaggi, **kw):
        chiamate.append({"messaggi": messaggi, **kw})
        assert motori.stima_token_prudente(messaggi) + MC.MAX_TOKEN_RIASSUNTO < 8192
        return f"Sintesi passo {len(chiamate)}", {"motivo": "stop"}

    blocco = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"B{i:02d} " + "x" * 4000}
              for i in range(16)]
    testo, err = MC.comprimi_storia(OLLAMA, "gemma4:e4b", blocco, finestra=8192, chiama=finto_chiama)
    assert err is None and testo == f"Sintesi passo {len(chiamate)}"
    assert len(chiamate) >= 2


# ── 7. fail-safe su errore o risposta vuota → avviso e fallback 32k ───────────

def test_failsafe_errore_e_risposta_vuota_ricade_su_potatura_32k(tmp_path, monkeypatch):
    viste = []

    def finto_errore(motore, modello, messaggi, **kw):
        viste.append({"messaggi": messaggi, **kw})
        if kw.get("max_token") == MC.MAX_TOKEN_RIASSUNTO:
            raise TimeoutError("sintesi lenta")
        yield {"tipo": "testo", "testo": "Risposta di fallback."}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto_errore)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    _popola_chat(Archivio(tmp_path / "dati"), cid, 30, lunghezza=7000)

    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "domanda finale"}))
    assert ev[-1]["tipo"] == "fine"
    assert any("Non sono riuscito a sintetizzare" in a for a in ev[-1]["avvisi"])
    assert any("Conversazione lunga" in a for a in ev[-1]["avvisi"])
    assert viste[-1]["finestra"] == 32768
    assert motori.stima_token_prudente(viste[-1]["messaggi"]) + 4096 <= 32768
    assert "riassunto" not in c.get(f"/api/conversazioni/{cid}").json()

    # Caso risposta vuota / solo <think>
    def finto_vuoto(motore, modello, messaggi, **kw):
        if kw.get("max_token") == MC.MAX_TOKEN_RIASSUNTO:
            yield {"tipo": "testo", "testo": "<think>solo pensiero</think>"}
            yield {"tipo": "fine", "motivo": "length", "finestra": kw.get("finestra"), "avvisi": []}
            return
        yield {"tipo": "testo", "testo": "Risposta ok."}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto_vuoto)
    cid2 = c.post("/api/conversazioni", json={}).json()["id"]
    _popola_chat(Archivio(tmp_path / "dati"), cid2, 10, lunghezza=1500)
    ev2 = _eventi(c.post("/api/chat", json={"conversazione": cid2, "testo": "domanda"}))
    assert any("Non sono riuscito a sintetizzare" in a for a in ev2[-1]["avvisi"])
    assert "riassunto" not in c.get(f"/api/conversazioni/{cid2}").json()


# ── 8. annullamento su «Ferma» durante la sintesi ─────────────────────────────

def test_annullamento_ferma_durante_sintesi(tmp_path, monkeypatch):
    controllo = motori.Scaricamento()
    chiamate = []

    def finto_stream(motore, modello, messaggi, **kw):
        chiamate.append(kw.get("max_token"))
        controllo.annulla()
        yield {"tipo": "testo", "testo": "parziale"}
        yield {"tipo": "fine", "motivo": "interrotta", "finestra": kw.get("finestra"), "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto_stream)
    monkeypatch.setattr(server, "Scaricamento", lambda: controllo)

    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    _popola_chat(Archivio(tmp_path / "dati"), cid, 10, lunghezza=1500)
    c.post("/api/chat", json={"conversazione": cid, "testo": "domanda"})

    assert chiamate == [MC.MAX_TOKEN_RIASSUNTO]      # la risposta principale non è partita
    conv = c.get(f"/api/conversazioni/{cid}").json()
    assert "riassunto" not in conv


# ── 9. retrocompatibilità Archivio e cache elenco() ───────────────────────────

def test_retrocompatibilita_archivio_e_cache_elenco(tmp_path):
    archivio = Archivio(tmp_path / "dati")
    conv = archivio.nuova()
    cid = conv["id"]
    archivio.aggiungi(cid, "utente", "prima domanda")
    archivio.aggiungi(cid, "assistente", "prima risposta")
    # Simula un file vecchio senza campo riassunto
    assert "riassunto" not in archivio.leggi(cid)
    assert MC.leggi_riassunto(archivio.leggi(cid), 2) is None
    prima_lista = archivio.elenco()
    assert len(prima_lista) == 1

    aggiornata = archivio.aggiorna_riassunto(cid, "Sintesi test", 2)
    assert aggiornata["riassunto"] == {"testo": "Sintesi test", "messaggi_coperti": 2}
    assert len(aggiornata["messaggi"]) == 2
    assert archivio.leggi(cid)["riassunto"]["testo"] == "Sintesi test"
    assert archivio.elenco()[0]["aggiornata"] == aggiornata["aggiornata"]


# ── 10. i vestiti non vengono toccati dalla compressione di Chat ──────────────

PLUGIN_VESTITO = '''
def esegui(contesto):
    yield {"tipo": "testo", "testo": f"storia={len(contesto.storia)}"}
    yield {"tipo": "fine", "avvisi": []}
'''


def test_vestiti_non_toccati_dalla_compressione_chat(tmp_path, monkeypatch):
    cartella = tmp_path / "vestiti"
    (cartella / "prova").mkdir(parents=True)
    (cartella / "prova" / "manifest.json").write_text(json.dumps({
        "id": "prova", "nome": "Prova", "descrizione": "d", "versione": "0.1.0",
        "fascia_minima": "T1", "richiede_docker": False, "pacchetto": "documenti", "tipo_input": "chat", "compito_hardware": "chat",
    }), encoding="utf-8")
    (cartella / "prova" / "plugin.py").write_text(PLUGIN_VESTITO, encoding="utf-8")

    chiamate = []
    monkeypatch.setattr(server, "chat_stream", lambda *a, **k: chiamate.append(1))
    c = _app(tmp_path, cartella_vestiti=cartella)
    cid = c.post("/api/conversazioni", json={"modo": "prova"}).json()["id"]
    _popola_chat(Archivio(tmp_path / "dati"), cid, 12, lunghezza=2000)

    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "vai", "modo": "prova"}))
    assert chiamate == []
    assert any(e["tipo"] == "testo" and e["testo"] == "storia=12" for e in ev)
    assert "riassunto" not in c.get(f"/api/conversazioni/{cid}").json()
