"""Ultime rifiniture di Chat prima di v0.1: interruttore «Ragionamento» e immagini per i modelli vision.

- motori.chat_stream(ragionamento=True): «think» acceso su Ollama, eventi «pensiero» separati da «testo»
  (campo `thinking`, `reasoning_content`/`reasoning`, tag <think>/<thinking> in testa al contenuto);
- immagini PNG/JPEG/WEBP: magic bytes, tetti, formato del carico per Ollama (`images`) e OpenAI
  (`image_url`), stima prudente dei token, controllo del modello senza vista, cronologia senza base64;
- il ragionamento non torna mai nella cronologia né nella sintesi di memoria_chat.

Tutto offline: i server di modelli sono simulati (httpx.MockTransport o chat_stream sostituito).
"""
import base64
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from verice import allegati as AL
from verice import memoria_chat, motori, server
from verice import vestiti as V
from verice.conversazioni import Archivio
from verice.server import crea_app

URL = "http://127.0.0.1:11434"
OLLAMA = motori.Motore("ollama", "Ollama", URL, ["gemma4:e4b", "llama3.2:3b"])
LMSTUDIO = motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234", ["qwen3.5-9b"])

# Immagini minime vere (solo l'intestazione conta per i magic bytes).
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 40
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 40
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 40


def _b64(dati: bytes) -> str:
    return base64.b64encode(dati).decode("ascii")


def _ollama(righe: list[dict], visti: list, stato: int = 200, corpo_errore: str = ""):
    def gestisci(req):
        visti.append(json.loads(req.content))
        if stato != 200:
            return httpx.Response(stato, text=corpo_errore)
        return httpx.Response(200, text="\n".join(json.dumps(r) for r in righe) + "\n")
    return httpx.Client(transport=httpx.MockTransport(gestisci))


def _openai(delte: list[dict], visti: list, stato: int = 200, corpo_errore: str = ""):
    def gestisci(req):
        visti.append(json.loads(req.content))
        if stato != 200:
            return httpx.Response(stato, text=corpo_errore)
        righe = [f"data: {json.dumps({'choices': [{'delta': d}]})}" for d in delte]
        righe.append(f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}]})}")
        righe.append("data: [DONE]")
        return httpx.Response(200, text="\n\n".join(righe) + "\n\n")
    return httpx.Client(transport=httpx.MockTransport(gestisci))


def _fine_ollama(**extra):
    return {"message": {"content": ""}, "done": True, "done_reason": "stop", "prompt_eval_count": 50,
            "eval_count": 5, **extra}


def _tipi(eventi):
    return [(e["tipo"], e.get("testo")) for e in eventi if e["tipo"] != "fine"]


# ── 1. motori: ragionamento su Ollama ─────────────────────────────────────────

def test_ollama_ragionamento_acceso_invia_think_true_ed_emette_pensiero():
    visti = []
    c = _ollama([{"message": {"thinking": "Prima "}}, {"message": {"thinking": "valuto."}},
                 {"message": {"content": "Risposta"}}, _fine_ollama()], visti)
    ev = list(motori.chat_stream(OLLAMA, "gemma4:e4b", [{"role": "user", "content": "ciao"}],
                                 client=c, ragionamento=True))
    assert visti[0]["think"] is True
    assert _tipi(ev) == [("pensiero", "Prima "), ("pensiero", "valuto."), ("testo", "Risposta")]
    assert ev[-1]["tipo"] == "fine" and ev[-1]["avvisi"] == []


def test_ollama_ragionamento_spento_resta_invariato():
    visti = []
    c = _ollama([{"message": {"thinking": "fra me"}}, {"message": {"content": "<think>x</think>Ok"}},
                 _fine_ollama()], visti)
    ev = list(motori.chat_stream(OLLAMA, "gemma4:e4b", [{"role": "user", "content": "ciao"}], client=c))
    assert visti[0]["think"] is False
    # Nessun evento «pensiero»: i tag restano nel testo come prima (chi li toglie lo fa già da sé).
    assert _tipi(ev) == [("testo", "<think>x</think>Ok")]


@pytest.mark.parametrize("pezzi,pensiero,testo", [
    (["<thi", "nk>ragiono", " ancora</th", "ink>\n\nRisposta", " finale"], "ragiono ancora", "Risposta finale"),
    (["  \n<thinking>", "piano</thinking>", "Fatto"], "piano", "Fatto"),
    (["Il tag <think> sta ", "nel mezzo"], "", "Il tag <think> sta nel mezzo"),
    (["<", "b>grassetto</b>"], "", "<b>grassetto</b>"),
])
def test_ollama_tag_think_in_testa_separati_dal_testo(pezzi, pensiero, testo):
    visti = []
    c = _ollama([*({"message": {"content": p}} for p in pezzi), _fine_ollama()], visti)
    ev = list(motori.chat_stream(OLLAMA, "qwen3:8b", [{"role": "user", "content": "x"}], client=c, ragionamento=True))
    assert "".join(e["testo"] for e in ev if e["tipo"] == "pensiero") == pensiero
    assert "".join(e["testo"] for e in ev if e["tipo"] == "testo") == testo


def test_ollama_think_rifiutato_dal_modello_ripiega_senza_ragionamento():
    visti = []

    def gestisci(req):
        corpo = json.loads(req.content)
        visti.append(corpo)
        if "think" in corpo:
            return httpx.Response(400, text='{"error":"\\"llama3.2:3b\\" does not support thinking"}')
        return httpx.Response(200, text=json.dumps({"message": {"content": "ok"}}) + "\n" + json.dumps(_fine_ollama()))
    c = httpx.Client(transport=httpx.MockTransport(gestisci))
    ev = list(motori.chat_stream(OLLAMA, "llama3.2:3b", [{"role": "user", "content": "x"}], client=c, ragionamento=True))
    assert visti[0]["think"] is True and "think" not in visti[1]
    assert _tipi(ev) == [("testo", "ok")]


# ── 2. motori: ragionamento su server compatibili OpenAI ──────────────────────

def test_openai_reasoning_content_e_reasoning_diventano_pensiero():
    visti = []
    c = _openai([{"reasoning_content": "llama.cpp pensa"}, {"reasoning": " / LM Studio pensa"},
                 {"content": "Risposta"}], visti)
    ev = list(motori.chat_stream(LMSTUDIO, "qwen3.5-9b", [{"role": "user", "content": "x"}], client=c,
                                 ragionamento=True))
    assert _tipi(ev) == [("pensiero", "llama.cpp pensa"), ("pensiero", " / LM Studio pensa"), ("testo", "Risposta")]


def test_openai_tag_think_in_testa_e_ragionamento_spento():
    visti = []
    c = _openai([{"content": "<think>bozza"}, {"content": "</think>Pulito"}], visti)
    ev = list(motori.chat_stream(LMSTUDIO, "m", [{"role": "user", "content": "x"}], client=c, ragionamento=True))
    assert _tipi(ev) == [("pensiero", "bozza"), ("testo", "Pulito")]
    visti = []
    c = _openai([{"reasoning_content": "nascosto"}, {"content": "<think>a</think>b"}], visti)
    ev = list(motori.chat_stream(LMSTUDIO, "m", [{"role": "user", "content": "x"}], client=c))
    assert _tipi(ev) == [("testo", "<think>a</think>b")]


# ── 3. allegati: immagini (magic bytes, MIME, tetti) ──────────────────────────

def test_immagini_valide_per_magic_bytes():
    for nome, mime, dati in (("schermo.png", "image/png", PNG), ("foto.JPG", "image/jpeg", JPEG),
                             ("foto.jpeg", "image/jpeg", JPEG), ("sticker.webp", "image/webp", WEBP)):
        r = AL.valida_immagine({"nome": nome, "mime": mime, "contenuto_b64": _b64(dati)})
        assert r["mime"] == mime and r["byte"] == len(dati) and r["base64"] == _b64(dati)
    # MIME assente (alcuni appunti non lo dicono): decide il contenuto, ma deve combaciare con l'estensione.
    assert AL.valida_immagine({"nome": "incollata.png", "contenuto_b64": _b64(PNG)})["mime"] == "image/png"


@pytest.mark.parametrize("voce,frammento", [
    ({"nome": "finta.png", "mime": "image/png", "contenuto_b64": _b64(b"#!/bin/sh\nrm -rf /\n")}, "non è un'immagine"),
    ({"nome": "foto.png", "mime": "image/png", "contenuto_b64": _b64(JPEG)}, "non corrisponde"),
    ({"nome": "foto.jpg", "mime": "image/png", "contenuto_b64": _b64(JPEG)}, "non corrisponde"),
    ({"nome": "foto.gif", "mime": "image/gif", "contenuto_b64": _b64(b"GIF89a" + b"\x00" * 20)}, "PNG, JPEG o WEBP"),
    ({"nome": "foto.png", "mime": "image/png", "contenuto_b64": "@@non base64@@"}, "base64"),
    ({"nome": "foto.webp", "mime": "image/webp", "contenuto_b64": _b64(b"RIFF\x00\x00\x00\x00AVI LIST")}, "non è"),
])
def test_immagini_camuffate_o_non_ammesse_rifiutate(voce, frammento):
    with pytest.raises(AL.ErroreAllegato, match=frammento):
        AL.valida_immagine(voce)


def test_tetti_numero_e_dimensione_immagini(monkeypatch):
    with pytest.raises(AL.ErroreAllegato, match="al massimo 4 immagini"):
        AL.prepara_immagini([{"nome": f"i{i}.png", "contenuto_b64": _b64(PNG)} for i in range(5)])
    grande = PNG + b"\x00" * (AL.MAX_BYTE_IMMAGINE + 1 - len(PNG))
    with pytest.raises(AL.ErroreAllegato) as e:
        AL.prepara_immagini([{"nome": "grande.png", "contenuto_b64": _b64(grande)}])
    assert e.value.stato_http == 413 and "8 MB" in str(e.value)
    per_motore, meta = AL.prepara_immagini([{"nome": "../a b.png", "mime": "image/png", "contenuto_b64": _b64(PNG)},
                                            {"nome": "c.webp", "contenuto_b64": _b64(WEBP)}])
    assert meta == [{"nome": "a_b.png", "mime": "image/png", "byte": len(PNG)},
                    {"nome": "c.webp", "mime": "image/webp", "byte": len(WEBP)}]
    assert per_motore == [{"mime": "image/png", "base64": _b64(PNG)}, {"mime": "image/webp", "base64": _b64(WEBP)}]


# ── 4. motori: carico delle immagini e stima dei token ────────────────────────

def test_ollama_immagini_nel_campo_images_del_messaggio_utente():
    visti = []
    c = _ollama([{"message": {"content": "Vedo un grafico."}}, _fine_ollama()], visti)
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "vecchio"},
            {"role": "user", "content": "Che cosa vedi?", "immagini": [{"mime": "image/png", "base64": _b64(PNG)},
                                                                     {"mime": "image/jpeg", "base64": _b64(JPEG)}]}]
    list(motori.chat_stream(OLLAMA, "gemma4:e4b", msgs, client=c))
    inviati = visti[0]["messages"]
    assert inviati[-1] == {"role": "user", "content": "Che cosa vedi?", "images": [_b64(PNG), _b64(JPEG)]}
    assert inviati[:2] == msgs[:2] and all("immagini" not in m for m in inviati)
    assert "immagini" in msgs[-1]           # la lista del chiamante non cambia


def test_openai_immagini_come_image_url_data():
    visti = []
    c = _openai([{"content": "ok"}], visti)
    msgs = [{"role": "user", "content": "Descrivi", "immagini": [{"mime": "image/webp", "base64": _b64(WEBP)}]}]
    list(motori.chat_stream(LMSTUDIO, "qwen3.5-9b", msgs, client=c))
    assert visti[0]["messages"] == [{"role": "user", "content": [
        {"type": "text", "text": "Descrivi"},
        {"type": "image_url", "image_url": {"url": "data:image/webp;base64," + _b64(WEBP)}}]}]
    visti = []
    c = _openai([{"content": "ok"}], visti)
    list(motori.chat_stream(LMSTUDIO, "m", [{"role": "user", "content": "", "immagini": msgs[0]["immagini"]}], client=c))
    assert [p["type"] for p in visti[0]["messages"][0]["content"]] == ["image_url"]     # niente testo vuoto


def test_stima_token_conta_le_immagini_e_la_finestra_sale_di_gradino():
    testo = {"role": "user", "content": "x" * 7000}
    con = dict(testo, immagini=[{"mime": "image/png", "base64": "QUJD"}] * 4)
    assert motori.stima_token_prudente([con]) - motori.stima_token_prudente([testo]) == 4 * motori.TOKEN_PER_IMMAGINE
    assert motori.stima_token([con]) - motori.stima_token([testo]) == 4 * motori.TOKEN_PER_IMMAGINE
    assert 1000 <= motori.TOKEN_PER_IMMAGINE <= 1500
    assert motori.finestra_a_gradini(motori.stima_token([testo]), 2048) == 8192
    assert motori.finestra_a_gradini(motori.stima_token([con]), 2048) == 16384


def test_errore_del_motore_sulle_immagini_diventa_leggibile():
    msgs = [{"role": "user", "content": "x", "immagini": [{"mime": "image/png", "base64": _b64(PNG)}]}]
    c = _ollama([], [], stato=500, corpo_errore='{"error":"this model is missing data required for image input"}')
    with pytest.raises(motori.ImmaginiNonSupportate, match="immagini"):
        list(motori.chat_stream(OLLAMA, "llama3.2:3b", msgs, client=c))
    c = _openai([], [], stato=400, corpo_errore='{"error":{"message":"image input is not supported"}}')
    with pytest.raises(motori.ImmaginiNonSupportate, match="gemma4"):
        list(motori.chat_stream(LMSTUDIO, "m", msgs, client=c))


# ── 5. server: Chat con immagini ───────────────────────────────────────────────

def _hw():
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 32.0, "ram_libera_gib": 16.0, "gpu": [],
            "memoria_unificata": False, "disco_libero_gib": 100.0}


def _app(tmp_path, info=None, motori_trovati=(OLLAMA,)):
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: list(motori_trovati), docker=False,
                   rileva_hardware=_hw, info=info or (lambda m, n: {}), rileva_kv=lambda: {"tipo": "f16"},
                   cartella_vestiti=V.CARTELLA_INTERNI)
    return TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})


def _eventi(r):
    return [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")]


def _registra(monkeypatch, risposte=None):
    viste = []

    def finto(motore, modello, messaggi, **kw):
        viste.append({"modello": modello, "messaggi": messaggi, **kw})
        for ev in (risposte or [{"tipo": "testo", "testo": "Vedo un grafico a barre."}]):
            yield ev
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}
    monkeypatch.setattr(server, "chat_stream", finto)
    return viste


SCELTA = {"motore_tipo": "ollama", "motore_url": URL, "modello": "gemma4:e4b"}


def test_chat_con_immagini_le_manda_al_modello_e_salva_solo_metadati(tmp_path, monkeypatch):
    viste = _registra(monkeypatch)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    pesante = PNG + b"\x07" * 200_000
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "", **SCELTA, "immagini": [
        {"nome": "schermata.png", "mime": "image/png", "contenuto_b64": _b64(pesante)}]}))
    assert ev[-1]["tipo"] == "fine"
    ultimo = viste[0]["messaggi"][-1]
    assert ultimo["role"] == "user" and ultimo["immagini"] == [{"mime": "image/png", "base64": _b64(pesante)}]

    conv = c.get(f"/api/conversazioni/{cid}").json()
    utente = conv["messaggi"][0]
    assert utente["immagini"] == [{"nome": "schermata.png", "mime": "image/png", "byte": len(pesante)}]
    assert utente["testo_utente"] == "" and conv["titolo"] == "schermata.png"
    file_conv = tmp_path / "dati" / "conversazioni" / f"{cid}.json"
    assert file_conv.stat().st_size < 5_000 and _b64(pesante)[:200] not in file_conv.read_text()

    # Turno dopo: nessuna immagine reinviata, solo una nota testuale che c'erano.
    c.post("/api/chat", json={"conversazione": cid, "testo": "E i colori?", **SCELTA})
    storia = viste[1]["messaggi"]
    assert all("immagini" not in m and "images" not in m for m in storia)
    assert "schermata.png" in storia[1]["content"] and "non" in storia[1]["content"]
    assert storia[-1] == {"role": "user", "content": "E i colori?"}


@pytest.mark.usefixtures("pacchetti_attivi")
def test_immagini_fuori_da_chat_rifiutate_con_400(tmp_path, monkeypatch):
    _registra(monkeypatch)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={"modo": "vuln_scanner"}).json()["id"]
    r = c.post("/api/chat", json={"conversazione": cid, "testo": "guarda", "modo": "vuln_scanner",
                                  "immagini": [{"nome": "a.png", "contenuto_b64": _b64(PNG)}]})
    assert r.status_code == 400 and "solo in Chat" in r.json()["detail"]
    assert Archivio(tmp_path / "dati").leggi(cid)["messaggi"] == []


def test_immagini_camuffate_o_troppe_rifiutate_senza_sporcare_archivio(tmp_path, monkeypatch):
    viste = _registra(monkeypatch)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    r = c.post("/api/chat", json={"conversazione": cid, "testo": "x", **SCELTA,
                                  "immagini": [{"nome": "a.png", "contenuto_b64": _b64(b"MZ\x90\x00 eseguibile")}]})
    assert r.status_code == 400 and "immagine" in r.json()["detail"]
    r = c.post("/api/chat", json={"conversazione": cid, "testo": "x", **SCELTA,
                                  "immagini": [{"nome": f"{i}.png", "contenuto_b64": _b64(PNG)} for i in range(5)]})
    assert r.status_code == 400
    assert viste == [] and Archivio(tmp_path / "dati").leggi(cid)["messaggi"] == []


def test_modello_noto_senza_vista_messaggio_chiaro_e_capacita_ignote_si_prova(tmp_path, monkeypatch):
    viste = _registra(monkeypatch)
    capacita = {"gemma4:e4b": ["completion", "vision", "tools"], "llama3.2:3b": ["completion", "tools"]}
    c = _app(tmp_path, info=lambda m, n: {"verice.capabilities": capacita[n]} if n in capacita else {})
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    img = [{"nome": "a.png", "contenuto_b64": _b64(PNG)}]
    r = c.post("/api/chat", json={"conversazione": cid, "testo": "x", "immagini": img,
                                  "motore_tipo": "ollama", "motore_url": URL, "modello": "llama3.2:3b"})
    assert r.status_code == 400
    assert "non vede le immagini" in r.json()["detail"] and "gemma4" in r.json()["detail"]
    assert viste == [] and Archivio(tmp_path / "dati").leggi(cid)["messaggi"] == []
    # Modello con «vision»: passa.
    assert _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "x", "immagini": img, **SCELTA}))[-1][
        "tipo"] == "fine"
    # Server OpenAI generico: nessuna capacità dichiarata, si prova comunque.
    c2 = _app(tmp_path / "b", motori_trovati=(LMSTUDIO,))
    cid2 = c2.post("/api/conversazioni", json={}).json()["id"]
    ev = _eventi(c2.post("/api/chat", json={"conversazione": cid2, "testo": "x", "immagini": img,
                                            "motore_tipo": "openai", "motore_url": LMSTUDIO.url,
                                            "modello": "qwen3.5-9b"}))
    assert ev[-1]["tipo"] == "fine" and viste[-1]["modello"] == "qwen3.5-9b"


def test_modalita_standard_ripiega_su_un_modello_installato_che_vede(tmp_path, monkeypatch):
    viste = _registra(monkeypatch)
    gib = 2 ** 30
    due = motori.Motore("ollama", "Ollama", URL, ["gemma4:e4b", "qwen3.5:9b"],
                        {"gemma4:e4b": int(8.9 * gib), "qwen3.5:9b": int(6.6 * gib)})
    capacita = {"gemma4:e4b": ["completion"], "qwen3.5:9b": ["completion", "vision"]}
    c = _app(tmp_path, info=lambda m, n: {"verice.capabilities": capacita[n]}, motori_trovati=(due,))
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "x",
                                           "immagini": [{"nome": "a.png", "contenuto_b64": _b64(PNG)}]}))
    scelto = next(e for e in ev if e["tipo"] == "modello")
    assert scelto["modello"] == "qwen3.5:9b" and "non vede le immagini" in scelto["nota"]
    assert scelto["dove"] in ("gpu", "mista", "cpu")
    assert viste[0]["modello"] == "qwen3.5:9b" and ev[-1]["tipo"] == "fine"
    # Senza immagini resta il modello scelto per la Chat.
    c.post("/api/chat", json={"conversazione": cid, "testo": "ancora"})
    assert viste[1]["modello"] == "gemma4:e4b"


def test_errore_immagini_del_motore_arriva_leggibile_alla_pagina(tmp_path, monkeypatch):
    def finto(motore, modello, messaggi, **kw):
        raise motori.ImmaginiNonSupportate("Il modello m non vede le immagini: scegli gemma4 o qwen3.5.")
        yield  # noqa
    monkeypatch.setattr(server, "chat_stream", finto)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "x", **SCELTA,
                                           "immagini": [{"nome": "a.png", "contenuto_b64": _b64(PNG)}]}))
    assert ev[-1] == {"tipo": "errore", "testo": "Il modello m non vede le immagini: scegli gemma4 o qwen3.5."}


def test_finestra_sale_di_gradino_con_le_immagini(tmp_path, monkeypatch):
    viste = _registra(monkeypatch)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    testo = "parola " * 1500           # 10,5k caratteri: ~3.100 token stimati, da soli stanno negli 8k
    c.post("/api/chat", json={"conversazione": cid, "testo": testo, **SCELTA})
    cid2 = c.post("/api/conversazioni", json={}).json()["id"]
    c.post("/api/chat", json={"conversazione": cid2, "testo": testo, **SCELTA,
                              "immagini": [{"nome": f"{i}.png", "contenuto_b64": _b64(PNG)} for i in range(4)]})
    assert viste[0]["finestra"] == 8192 and viste[1]["finestra"] == 16384


# ── 6. server: Ragionamento ────────────────────────────────────────────────────

PENSIERO = [{"tipo": "pensiero", "testo": "Penso "}, {"tipo": "pensiero", "testo": "SEGRETO-RAGIONAMENTO"},
            {"tipo": "testo", "testo": "Risposta."}]


def test_ragionamento_in_chat_inoltrato_salvato_e_mai_reinviato(tmp_path, monkeypatch):
    viste = _registra(monkeypatch, PENSIERO)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "domanda", "ragionamento": True, **SCELTA}))
    assert viste[0]["ragionamento"] is True
    assert [e for e in ev if e["tipo"] == "pensiero"] == PENSIERO[:2]
    risposta = c.get(f"/api/conversazioni/{cid}").json()["messaggi"][1]
    assert risposta["testo"] == "Risposta." and risposta["pensiero"] == "Penso SEGRETO-RAGIONAMENTO"

    c.post("/api/chat", json={"conversazione": cid, "testo": "seguito", **SCELTA})
    assert viste[1]["ragionamento"] is False
    assert "SEGRETO" not in json.dumps(viste[1]["messaggi"])
    assert viste[1]["messaggi"][2] == {"role": "assistant", "content": "Risposta."}


def test_ragionamento_spento_di_default_e_vecchie_chat_senza_campo(tmp_path, monkeypatch):
    viste = _registra(monkeypatch)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    c.post("/api/chat", json={"conversazione": cid, "testo": "ciao", **SCELTA})
    assert viste[0]["ragionamento"] is False
    assert "pensiero" not in c.get(f"/api/conversazioni/{cid}").json()["messaggi"][1]


def test_solo_ragionamento_senza_testo_si_salva_comunque(tmp_path, monkeypatch):
    _registra(monkeypatch, [{"tipo": "pensiero", "testo": "solo pensieri"}])
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    c.post("/api/chat", json={"conversazione": cid, "testo": "x", "ragionamento": True, **SCELTA})
    msgs = c.get(f"/api/conversazioni/{cid}").json()["messaggi"]
    assert len(msgs) == 2 and msgs[1]["testo"] == "" and msgs[1]["pensiero"] == "solo pensieri"


def test_ragionamento_ignorato_sui_vestiti(tmp_path, monkeypatch):
    """Un vestito strutturato non riceve il ragionamento e i suoi eventi «pensiero» non passano."""
    import textwrap
    base = tmp_path / "vestiti"
    d = base / "prova"
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({
        "id": "prova", "nome": "Prova", "descrizione": "x", "versione": "0.1.0", "fascia_minima": "T1",
        "richiede_docker": False, "pacchetto": "documenti", "tipo_input": "chat", "compito_hardware": "chat"}), encoding="utf-8")
    (d / "plugin.py").write_text(textwrap.dedent('''
        def esegui(c):
            yield {"tipo": "pensiero", "testo": "NON-DEVE-PASSARE " + str(hasattr(c, "ragionamento"))}
            yield {"tipo": "testo", "testo": "ok"}
            yield {"tipo": "fine", "avvisi": []}
    '''), encoding="utf-8")
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [OLLAMA], docker=False, rileva_hardware=_hw,
                   info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"}, cartella_vestiti=base)
    c = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})
    cid = c.post("/api/conversazioni", json={"modo": "prova"}).json()["id"]
    r = c.post("/api/chat", json={"conversazione": cid, "testo": "x", "modo": "prova", "ragionamento": True, **SCELTA})
    assert r.status_code == 200 and "NON-DEVE-PASSARE" not in r.text
    assert "pensiero" not in c.get(f"/api/conversazioni/{cid}").json()["messaggi"][1]


def test_pensiero_escluso_dalla_sintesi_di_memoria_chat(tmp_path, monkeypatch):
    """Conversazione lunga con ragionamenti salvati: la chiamata di sintesi non li vede mai."""
    chiamate = []

    def finto(motore, modello, messaggi, **kw):
        chiamate.append({"messaggi": messaggi, **kw})
        yield {"tipo": "testo", "testo": "riassunto breve" if kw.get("max_token") == memoria_chat.MAX_TOKEN_RIASSUNTO
               else "ok"}
        yield {"tipo": "fine", "motivo": "stop", "finestra": kw.get("finestra"), "avvisi": []}
    monkeypatch.setattr(server, "chat_stream", finto)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    a = Archivio(tmp_path / "dati")
    for i in range(10):
        a.aggiungi(cid, "utente", f"domanda {i} " + "testo " * 600)
        a.aggiungi(cid, "assistente", f"risposta {i} " + "testo " * 600, pensiero="PENSIERO-SEGRETO " * 50)
    c.post("/api/chat", json={"conversazione": cid, "testo": "ancora", **SCELTA})
    assert any(ch.get("max_token") == memoria_chat.MAX_TOKEN_RIASSUNTO for ch in chiamate)     # sintesi avvenuta
    assert all("PENSIERO-SEGRETO" not in json.dumps(ch["messaggi"]) for ch in chiamate)
    assert all(not ch.get("ragionamento") for ch in chiamate)


def test_titoli_e_memoria_non_accendono_il_ragionamento():
    import inspect
    assert inspect.signature(motori.chat_stream).parameters["ragionamento"].default is False
    assert "ragionamento" not in inspect.getsource(memoria_chat)


# ── 7. rifinitura: `</think>` senza apertura ─────────────────────────────────

def _ricomponi(eventi):
    """(pensiero, testo) come li vede la pagina: «riclassifica» sposta il testo dato finora nel pensiero."""
    pensiero, testo = "", ""
    for e in eventi:
        if e["tipo"] == "pensiero":
            pensiero += e["testo"]
        elif e["tipo"] == "testo":
            testo += e["testo"]
        elif e["tipo"] == "riclassifica":
            pensiero, testo = pensiero + testo, ""
    return pensiero, testo


@pytest.mark.parametrize("pezzi,pensiero,testo,riclassificato", [
    # Template che mette <think> nel prompt: si vede solo la chiusura, anche spezzata.
    (["Devo valutare ", "le opzioni.</thi", "nk>\n\nEcco la risposta."], "Devo valutare le opzioni.",
     "Ecco la risposta.", True),
    (["ragiono</THINKING>  Fatto"], "ragiono", "Fatto", True),
    # Solo la prima chiusura orfana conta; la seconda resta testo.
    (["a</think>b</think>c"], "a", "b</think>c", True),
    # Tag citato nel codice o dopo un'apertura nel testo: nessuna riclassifica.
    (["Usa così:\n```\n", "</think>\n```\nfine"], "", "Usa così:\n```\n</think>\n```\nfine", False),
    (["Il tag `</think>` chiude"], "", "Il tag `</think>` chiude", False),
    (["Scrivi <think>x", "</think> così"], "", "Scrivi <think>x</think> così", False),
])
def test_chiusura_think_senza_apertura(pezzi, pensiero, testo, riclassificato):
    visti = []
    c = _ollama([*({"message": {"content": p}} for p in pezzi), _fine_ollama()], visti)
    ev = list(motori.chat_stream(OLLAMA, "qwen3:8b", [{"role": "user", "content": "x"}], client=c, ragionamento=True))
    assert _ricomponi(ev) == (pensiero, testo)
    assert any(e["tipo"] == "riclassifica" for e in ev) is riclassificato


def test_chiusura_orfana_su_openai_avvisi_e_chat_completa(monkeypatch):
    visti = []
    c = _openai([{"content": "solo bozza"}, {"content": "</think>"}], visti)
    ev = list(motori.chat_stream(LMSTUDIO, "m", [{"role": "user", "content": "x"}], client=c, ragionamento=True))
    assert _ricomponi(ev) == ("solo bozza", "")
    assert ev[-1]["avvisi"] == [motori.AVVISO_SOLO_RAGIONAMENTO]        # dopo la riclassifica non c'è risposta
    # Spento: tutto invariato, la chiusura resta nel testo.
    c = _openai([{"content": "a</think>b"}], [])
    ev = list(motori.chat_stream(LMSTUDIO, "m", [{"role": "user", "content": "x"}], client=c))
    assert _tipi(ev) == [("testo", "a</think>b")]
    # chat_completa: la parte riclassificata non resta nel testo.
    c = _openai([{"content": "bozza"}, {"content": "</think>Netto"}], [])
    testo, fine = motori.chat_completa(LMSTUDIO, "m", [{"role": "user", "content": "x"}], client=c, ragionamento=True)
    assert testo == "Netto" and fine["tipo"] == "fine"


def test_riclassifica_dal_server_salvata_come_pensiero(tmp_path, monkeypatch):
    _registra(monkeypatch, [{"tipo": "testo", "testo": "bozza interna"}, {"tipo": "riclassifica"},
                            {"tipo": "testo", "testo": "Risposta."}])
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "x", "ragionamento": True, **SCELTA}))
    assert {"tipo": "riclassifica"} in ev
    risposta = c.get(f"/api/conversazioni/{cid}").json()["messaggi"][1]
    assert risposta["testo"] == "Risposta." and risposta["pensiero"] == "bozza interna"


# ── 8. rifinitura: tetto sul corpo di POST /api/chat ──────────────────────────

def test_corpo_chat_oltre_il_tetto_413_leggibile_senza_sporcare(tmp_path, monkeypatch):
    viste = _registra(monkeypatch)
    monkeypatch.setattr(server, "MAX_CORPO_CHAT", 4096)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    r = c.post("/api/chat", json={"conversazione": cid, "testo": "x" * 5000, **SCELTA})
    assert r.status_code == 413 and r.json() == {"detail": server.AVVISO_CORPO_CHAT}
    # Senza Content-Length (a pezzi): il tetto vale lo stesso.
    corpo = json.dumps({"conversazione": cid, "testo": "y" * 5000}).encode()
    r = c.post("/api/chat", content=iter([corpo[:3000], corpo[3000:]]), headers={"content-type": "application/json"})
    assert r.status_code == 413 and "troppo grande" in r.json()["detail"]
    assert viste == [] and Archivio(tmp_path / "dati").leggi(cid)["messaggi"] == []
    # Sotto il tetto tutto come prima, compresi gli errori di validazione (422) e il JSON rotto (400).
    assert c.post("/api/chat", json={"testo": "manca la conversazione"}).status_code == 422
    assert c.post("/api/chat", content=b"{rotto", headers={"content-type": "application/json"}).status_code == 400
    assert _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "ciao", **SCELTA}))[-1]["tipo"] == "fine"


def test_tetto_corpo_chat_contiene_quattro_immagini_massime(tmp_path, monkeypatch):
    """Il tetto reale lascia passare il caso peggiore ammesso: 4 immagini da 8 MiB più testo."""
    viste = _registra(monkeypatch)
    c = _app(tmp_path)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    massima = _b64(PNG + b"\x00" * (AL.MAX_BYTE_IMMAGINE - len(PNG)))
    corpo = {"conversazione": cid, "testo": "è" * 50_000, **SCELTA,
             "immagini": [{"nome": f"{i}.png", "mime": "image/png", "contenuto_b64": massima} for i in range(4)]}
    assert len(json.dumps(corpo)) < server.MAX_CORPO_CHAT
    ev = _eventi(c.post("/api/chat", json=corpo))
    assert ev[-1]["tipo"] == "fine" and len(viste[0]["messaggi"][-1]["immagini"]) == 4


# ── 9. rifinitura: errori «il modello non vede» riconosciuti, gli altri no ────

@pytest.mark.parametrize("errore", [
    '"llama3.2:3b" does not support images',
    "model does not support image input",
    "this model is missing data required for image input",
    "image input is not supported - hint: if this is unexpected, you may need to provide the mmproj",
    "Model does not support images. Please use a model that does.",
    "Vision is not supported for this model",
    "multimodal is not enabled on this server",
    "Invalid content type: image_url",
])
def test_errori_non_vision_riconosciuti(errore):
    assert motori._errore_immagini(errore)


@pytest.mark.parametrize("errore", [
    "model requires more system memory (12.3 GiB) than is available",
    "CUDA error: out of memory while encoding image",
    "the request exceeds the available context size, image tokens included",
    "image too large: 9000x9000",
    'model "llava:7b" not found, try pulling it first',
    "failed to decode image: corrupt JPEG data",
    "unexpected EOF",
    "server busy, please try again",
])
def test_errori_non_correlati_non_mascherati(errore):
    assert not motori._errore_immagini(errore)


def test_errori_a_meta_flusso_con_immagini():
    msgs = [{"role": "user", "content": "x", "immagini": [{"mime": "image/png", "base64": _b64(PNG)}]}]
    c = _ollama([{"error": "model does not support image input"}], [])
    with pytest.raises(motori.ImmaginiNonSupportate, match="gemma4"):
        list(motori.chat_stream(OLLAMA, "llama3.2:3b", msgs, client=c))
    c = _ollama([{"error": "CUDA error: out of memory while encoding image"}], [])
    with pytest.raises(RuntimeError, match="out of memory") as e:
        list(motori.chat_stream(OLLAMA, "gemma4:e4b", msgs, client=c))
    assert not isinstance(e.value, motori.ImmaginiNonSupportate)
    c = _ollama([], [], stato=500, corpo_errore='{"error":"model requires more system memory than is available"}')
    with pytest.raises(RuntimeError, match="HTTP 500") as e:
        list(motori.chat_stream(OLLAMA, "gemma4:e4b", msgs, client=c))
    assert not isinstance(e.value, motori.ImmaginiNonSupportate)
    # Lo stesso errore di immagini senza immagini nel messaggio: errore normale.
    c = _ollama([{"error": "model does not support image input"}], [])
    with pytest.raises(RuntimeError) as e:
        list(motori.chat_stream(OLLAMA, "m", [{"role": "user", "content": "x"}], client=c))
    assert not isinstance(e.value, motori.ImmaginiNonSupportate)
