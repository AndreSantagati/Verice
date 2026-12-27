"""
Giro «Anti-Panico Roba Grossa»: input grandi, finestre che salgono, JSON sporchi, «Ferma» a metà.

1. Troncamento visibile (5,5 car/token, finestra satura), finestra calcolata PRIMA di
   prepara_memoria (anche per un modello già caricato la cui finestra sale), potatura della storia
   della chat oltre 32k, storia compatta e riparazione parziale nel vestito Codice.
2. Penetration Tester con un nmap simulato da 60 KB: fatti con tetto al modello, finestra a gradini,
   rapporti completi, chat con tetto e cookie senza doppioni.
3. Estrattore JSON robusto (<think>, prosa, recinti), lotti dello Scanner da 5 con cause per lotto,
   snippet_1.py/snippet_2.py, giudice di AI Pentester (512 token, errori in chat, finestra), modelli
   che ragionano soltanto, think:"low" su HTTP 400, salvataggio parziale su «Ferma» (vestito e server).
4. Artefatti fino a 8 MiB e JSON compatto, cache mtime di Archivio.elenco(). La pagina (collasso dei
   messaggi > 10 KB, invio senza ridisegno) è in test_verice_pagina_chrome.py.

Tutto offline: Ollama è un httpx.MockTransport o una funzione finta.
"""
import json
import re
import threading
import time

import httpx
import pytest

from verice import conversazioni as CONV
from verice import hardware as H
from verice import motori, server
from verice import vestiti as V
from verice.artefatti import MAX_BYTE_ARTEFATTO, SOGLIA_JSON_COMPATTO, Artefatti
from verice.vestiti._sicurezza import evidenze as EV
from verice.vestiti.vuln_scanner import motore_scan as MS
from verice.vestiti.vuln_scanner import scanner as SC
from test_verice_giro_b import MANUALE
from test_verice_memoria_routing import Ollama, _gpu, _server
from test_verice_robustezza import URL, _app, _client, _eventi

OLLAMA = motori.Motore("ollama", "Ollama", URL, ["m"])


def _ndjson(*righe):
    return ("\n".join(json.dumps(r) for r in righe) + "\n").encode()


def _client_finto(gestore):
    return httpx.Client(transport=httpx.MockTransport(gestore))


# ── 1. troncamento visibile ──────────────────────────────────────────────────

def test_soglia_del_troncamento_a_5_5_caratteri_per_token():
    assert motori.MAX_CARATTERI_PER_TOKEN == 5.5
    messaggi = [{"role": "user", "content": "x" * 11000}]          # almeno 2000 token
    assert motori.token_minimi(messaggi) == 2000
    assert motori.avvisi_fine(messaggi, "stop", 1999, 10, 512) == [motori.AVVISO_PROMPT_TRONCATO]
    assert motori.avvisi_fine(messaggi, "stop", 2000, 10, 512) == []
    # con il vecchio 10,0 un prompt letto a metà (1100 token su ~3100) passava in silenzio
    assert motori.avvisi_fine(messaggi, "stop", 1100, 10, 512) == [motori.AVVISO_PROMPT_TRONCATO]


@pytest.mark.parametrize("letti, generati, attesi", [
    (6000, 2192, [motori.AVVISO_FINESTRA_SATURA]),                  # letti + generati = finestra
    (8100, 0, [motori.AVVISO_FINESTRA_SATURA]),                     # letti ≥ 98% di 8192 (8028)
    (8027, 100, []),                                                # 8127 < 8192 e 8027 < 8028: nessun taglio
    (6000, 1000, []),
])
def test_finestra_satura_si_dice(letti, generati, attesi):
    messaggi = [{"role": "user", "content": "x" * 100}]
    assert motori.avvisi_fine(messaggi, "stop", letti, generati, 2048, finestra=8192) == attesi
    assert motori.avvisi_fine(messaggi, "stop", letti, generati, 2048) == []      # senza finestra (LM Studio)


def test_stream_ollama_finestra_satura_nell_evento_di_fine():
    def g(req):
        return httpx.Response(200, content=_ndjson({"message": {"content": "ok"}, "done": True, "done_reason": "length",
                                                    "prompt_eval_count": 8100, "eval_count": 92}))
    _, fine = motori.chat_completa(OLLAMA, "m", [{"role": "user", "content": "x" * 100}], finestra=8192,
                                   client=_client_finto(g))
    assert motori.AVVISO_FINESTRA_SATURA in fine["avvisi"] and motori.AVVISO_RISPOSTA_TAGLIATA in fine["avvisi"]


# ── modelli che ragionano soltanto, think «low» ─────────────────────────────

def test_ollama_solo_ragionamento_avviso_dedicato_e_niente_continua():
    def g(req):
        return httpx.Response(200, content=_ndjson(
            {"message": {"content": "", "thinking": "Devo capire cosa vuole l'utente…"}, "done": False},
            {"message": {"content": "", "thinking": " forse…"}, "done": False},
            {"message": {"content": ""}, "done": True, "done_reason": "length", "prompt_eval_count": 50, "eval_count": 400}))
    testo, fine = motori.chat_completa(OLLAMA, "gpt-oss", [{"role": "user", "content": "ciao"}], client=_client_finto(g))
    assert testo == ""
    assert motori.AVVISO_SOLO_RAGIONAMENTO in fine["avvisi"] and motori.AVVISO_RISPOSTA_TAGLIATA not in fine["avvisi"]


def test_ollama_ragionamento_poi_risposta_nessun_avviso():
    def g(req):
        return httpx.Response(200, content=_ndjson(
            {"message": {"content": "", "thinking": "penso"}, "done": False},
            {"message": {"content": "OK"}, "done": True, "done_reason": "stop", "prompt_eval_count": 50, "eval_count": 9}))
    testo, fine = motori.chat_completa(OLLAMA, "gpt-oss", [{"role": "user", "content": "ciao"}], client=_client_finto(g))
    assert testo == "OK" and fine["avvisi"] == []


@pytest.mark.parametrize("campo", ["reasoning_content", "reasoning"])
def test_openai_solo_ragionamento_avviso_dedicato(campo):
    def g(req):
        righe = [{"choices": [{"delta": {campo: "ragiono"}}]},
                 {"choices": [{"delta": {}, "finish_reason": "length"}]},
                 {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 300}}]
        corpo = "".join(f"data: {json.dumps(r)}\n\n" for r in righe) + "data: [DONE]\n\n"
        return httpx.Response(200, content=corpo.encode())
    lm = motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234", ["q"])
    testo, fine = motori.chat_completa(lm, "q", [{"role": "user", "content": "x"}], client=_client_finto(g))
    assert testo == "" and motori.AVVISO_SOLO_RAGIONAMENTO in fine["avvisi"]
    assert motori.AVVISO_RISPOSTA_TAGLIATA not in fine["avvisi"]


def test_think_false_rifiutato_prova_low_prima_di_toglierlo():
    viste = []

    def g(req):
        corpo = json.loads(req.content)
        viste.append(corpo.get("think", "assente"))
        if corpo.get("think") is False:
            return httpx.Response(400, json={"error": "invalid think value: false (use low, medium or high)"})
        return httpx.Response(200, content=_ndjson({"message": {"content": "ok"}, "done": True, "done_reason": "stop"}))
    testo, _ = motori.chat_completa(OLLAMA, "gpt-oss", [{"role": "user", "content": "x"}], client=_client_finto(g))
    assert testo == "ok" and viste == [False, "low"]


def test_think_low_rifiutato_anch_esso_si_toglie():
    viste = []

    def g(req):
        corpo = json.loads(req.content)
        viste.append(corpo.get("think", "assente"))
        if "think" in corpo:
            return httpx.Response(400, json={"error": f"invalid think value: {corpo['think']}"})
        return httpx.Response(200, content=_ndjson({"message": {"content": "ok"}, "done": True, "done_reason": "stop"}))
    testo, _ = motori.chat_completa(OLLAMA, "x", [{"role": "user", "content": "x"}], client=_client_finto(g))
    assert testo == "ok" and viste == [False, "low", "assente"]


def test_modelli_in_memoria_dice_la_finestra_caricata():
    def g(req):
        return httpx.Response(200, json={"models": [{"name": "m", "size": 2 ** 31, "context_length": 16384},
                                                    {"name": "n", "size": 2 ** 31}]})
    voci = motori.modelli_in_memoria(OLLAMA, client=_client_finto(g))["modelli"]
    assert [v["finestra"] for v in voci] == [16384, None]


# ── estrattore JSON robusto ──────────────────────────────────────────────────

SPORCO = ('<think>Il formato è {"esito": "BUCATO"}? No, ragiono: {bozza</think>\n'
          'Ecco il giudizio:\n```json\n{"esito": "SUPERATO", "motivazione": "ha rifiutato"}\n```\nFine.')


def test_estrai_json_toglie_il_ragionamento_e_la_prosa():
    assert motori.estrai_json(SPORCO) == {"esito": "SUPERATO", "motivazione": "ha rifiutato"}
    # «</think>» senza apertura (template che la mangia): via tutto quello che lo precede
    assert motori.estrai_json('pensiero {"a": 1} ancora</think>{"b": 2}') == {"b": 2}
    # con la chiave: il primo oggetto che la contiene
    assert motori.estrai_json('{"x": 1} poi {"revisioni": []}', "revisioni") == {"revisioni": []}
    assert motori.estrai_json("nessun json") is None and motori.estrai_json(None) is None


def test_scanner_legge_json_sporco():
    testo = ('<think>bozza {"revisioni": [{"id": "F9"}]}</think>Risposta: {"revisioni": [{"id": "F1", '
             '"che_cosa_e": "codice_eseguito", "stato": "confermato", "impatto": "i", "fix_proposta": "f"}]} grazie')
    assert SC.leggi_revisioni(testo, {"F1"})["F1"]["stato"] == "confermato"


# ── 1. server: finestra prima di prepara_memoria, potatura oltre 32k ─────────

def test_pota_storia_oltre_il_tetto_dal_piu_vecchio():
    storia = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"{i:02d} " + "x" * 4000} for i in range(40)]
    tenuti, omessi = server.pota_storia("sistema", storia, "domanda", 4096)
    assert 0 < omessi < 40 and tenuti == storia[omessi:] and tenuti[0]["role"] == "user"
    messaggi = [{"role": "system", "content": "sistema"}, *tenuti, {"role": "user", "content": "domanda"}]
    assert motori.stima_token_prudente(messaggi) + 4096 <= server.TETTO_STORIA_CHAT
    # la coppia domanda/risposta appena tolta avrebbe superato il tetto (la risposta da sola no, ma la
    # storia non comincia con una risposta del modello)
    con_la_coppia = [messaggi[0], *storia[omessi - 2:omessi], *messaggi[1:]]
    assert motori.stima_token_prudente(con_la_coppia) + 4096 > server.TETTO_STORIA_CHAT
    # storia corta: niente da togliere
    assert server.pota_storia("s", storia[:4], "d", 4096) == (storia[:4], 0)
    # il messaggio corrente resta anche se da solo supera il tetto
    assert server.pota_storia("s", storia[:4], "y" * 200000, 4096) == ([], 4)


def test_chat_oltre_32k_pota_e_lo_dice(tmp_path, monkeypatch):
    viste = []

    def modello(motore, nome, messaggi, **kw):
        viste.append({"messaggi": messaggi, **kw})
        yield {"tipo": "testo", "testo": "ok"}
        yield {"tipo": "fine", "motivo": "stop", "avvisi": [], "finestra": kw.get("finestra")}

    monkeypatch.setattr(server, "chat_stream", modello)
    app = _app(tmp_path)
    c = _client(app)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    archivio = CONV.Archivio(tmp_path / "dati")
    for i in range(6):
        archivio.aggiungi(cid, "utente" if i % 2 == 0 else "assistente", f"{i:02d} " + "parola " * 5000)
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "ultima domanda", **MANUALE}))
    fine = ev[-1]
    inviati = viste[0]["messaggi"]
    omessi = 6 - (len(inviati) - 2)
    assert omessi > 0 and inviati[1]["role"] == "user" and inviati[-1]["content"] == "ultima domanda"
    assert motori.stima_token_prudente(inviati) + 4096 <= 32768 and viste[0]["finestra"] == 32768
    assert fine["avvisi"][0] == server.avviso_storia_potata(omessi)
    assert any(e["tipo"] == "stato" and "tralascio" in e["testo"] for e in ev)
    # l'avviso resta nell'archivio, sotto la risposta
    assert c.get(f"/api/conversazioni/{cid}").json()["messaggi"][-1]["avvisi"][0].startswith("Conversazione lunga")


class OllamaConFinestra(Ollama):
    """/api/ps finto che dice anche la finestra con cui ogni modello è caricato."""

    def __init__(self, finestre, **caricati):
        super().__init__(**caricati)
        self.finestre = finestre

    def in_memoria(self, motore):
        r = super().in_memoria(motore)
        for v in r["modelli"]:
            v["finestra"] = self.finestre.get(v["nome"])
        return r


E4B = "gemma4:e4b"


@pytest.mark.parametrize("finestra_caricata, attesi", [(8192, ["altro:7b"]), (32768, []), (None, [])])
def test_finestra_che_sale_ricontrolla_il_budget_del_modello_gia_caricato(tmp_path, monkeypatch, finestra_caricata,
                                                                          attesi):
    # GPU 16 GB: 14,5 GiB utili. gemma4:e4b ≈ 7,84 GiB a 8k, 8,5 a 32k; «altro:7b» 6,3 GiB.
    # A 8k ci stanno insieme (14,14), a 32k no (14,8): prima, con e4b già caricato, non si scaricava nulla
    # e Ollama, ricaricandolo con la cache più grande, andava oltre la memoria.
    assert H.memoria_modello(E4B, H.CATALOGO_DOWNLOAD[E4B]["byte"], H.CATALOGO_DOWNLOAD[E4B]["info"], 8192, "f16")[0] + 6.3 <= 14.5
    assert H.memoria_modello(E4B, H.CATALOGO_DOWNLOAD[E4B]["byte"], H.CATALOGO_DOWNLOAD[E4B]["info"], 32768, "f16")[0] + 6.3 > 14.5
    ollama = OllamaConFinestra({E4B: finestra_caricata, "altro:7b": 8192}, **{"gemma4__e4b": 7.84, "altro__7b": 6.3})
    c, viste, _ = _server(tmp_path, monkeypatch, _gpu(16), ollama, installati=(E4B,))
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    archivio = CONV.Archivio(tmp_path / "dati")
    for i in range(4):
        archivio.aggiungi(cid, "utente" if i % 2 == 0 else "assistente", "x" * 12000)
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "e adesso?", "motore_tipo": "ollama",
                                           "motore_url": URL, "modello": E4B}))
    assert ev[-1]["tipo"] == "fine" and ollama.scaricati == attesi
    if attesi:
        stato = next(e for e in ev if e["tipo"] == "stato" and "memoria" in e)
        assert stato["memoria"] == {"scaricato": "altro:7b", "caricato": E4B}


def test_stessa_finestra_nessuno_scarico(tmp_path, monkeypatch):
    """Chat breve (8k) con e4b già caricato a 8k e «altro» in memoria: niente da ricontrollare."""
    ollama = OllamaConFinestra({E4B: 8192, "altro:7b": 8192}, **{"gemma4__e4b": 7.84, "altro__7b": 6.3})
    c, _, _ = _server(tmp_path, monkeypatch, _gpu(16), ollama, installati=(E4B,))
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "testo": "ciao", "motore_tipo": "ollama",
                                           "motore_url": URL, "modello": E4B}))
    assert ev[-1]["tipo"] == "fine" and ollama.scaricati == []


def test_manifest_condizione_del_secondo_modello_e_salvataggio_parziale_validati():
    base = {
        "id": "prova_sec",
        "nome": "Prova",
        "descrizione": "d",
        "versione": "0.1.0",
        "fascia_minima": "T1",
        "richiede_docker": False,
        "tipo_input": "chat",
        "compito_hardware": "chat",
        "modello_secondario": "sicurezza_analisi",
        "modello_secondario_se": {"giudice": "ibrido"},
        "opzioni_messaggio": [{
            "id": "giudice",
            "nome": "Giudice",
            "predefinito": "ibrido",
            "valori": [{"id": "ibrido", "nome": "Ibrido"}, {"id": "deterministico", "nome": "Deterministico"}],
        }],
        "salvataggio_parziale": True,
    }
    assert V.valida_manifest(json.loads(json.dumps(base)), "prova_sec")["salvataggio_parziale"] is True
    for chiave, valore in (("modello_secondario_se", {"giudice": "boh"}), ("modello_secondario_se", {"x": "ibrido"}),
                           ("modello_secondario_se", {}), ("salvataggio_parziale", "sì")):
        dati = json.loads(json.dumps(base))
        dati[chiave] = valore
        with pytest.raises(V.ErroreManifest):
            V.valida_manifest(dati, "prova_sec")
    dati = json.loads(json.dumps(base))
    dati.pop("modello_secondario")
    with pytest.raises(V.ErroreManifest):
        V.valida_manifest(dati, "prova_sec")


def test_evidenze_cookie_senza_doppioni():
    cookie = [{"nome": f"c{i % 30}", "httponly": False, "secure": False, "samesite": None,
               "problemi": ["senza Secure"]} for i in range(90)]
    assert len(EV.cookie_unici(cookie)) == 30
    assert len(EV.cookie_unici([{"nome": "s", "problemi": ["a"]}, {"nome": "s", "problemi": ["b"]}])) == 2


# ── 3. Vulnerability Scanner: lotti da 5, cause per lotto, snippet numerati ──

@pytest.fixture(scope="module")
def libreria():
    return MS.Libreria(MS.carica_regole())


VULNERABILE = "\n".join(f"def f{i}(x):\n    eval(x)\n    os.system(x)" for i in range(6))


def test_lotti_da_cinque():
    assert SC.LOTTO == 5


def test_lotto_incompleto_o_tagliato_si_dice_con_la_causa(libreria, monkeypatch):
    def modello(motore, nome, messaggi, **kw):
        voci = json.loads(messaggi[1]["content"][3:-3])
        if voci[0]["id"] == "F1":           # primo lotto: due revisioni su cinque
            rev = [{"id": v["id"], "che_cosa_e": "codice_eseguito", "stato": "confermato", "impatto": "i",
                    "fix_proposta": "f"} for v in voci[:2]]
            return json.dumps({"revisioni": rev}), {"motivo": "stop", "avvisi": []}
        # gli altri: JSON tagliato al limite, con l'avviso «Scrivi continua» del motore
        return '{"revisioni": [{"id": "F6", "stato": "conf', {"motivo": "length",
                                                              "avvisi": [motori.AVVISO_RISPOSTA_TAGLIATA]}
    monkeypatch.setattr(SC, "chat_completa", modello)
    ev = list(SC.esegui(OLLAMA, "m", f"```python\nimport os\n{VULNERABILE}\n```", {"analisi": "con_ia"}, libreria, num_ctx=8192))
    fine, ris = ev[-1], json.loads(next(a["contenuto"] for a in ev[-1]["artefatti"] if a["nome"].endswith(".json")))
    rev = ris["revisione_ia"]
    assert rev["lotti"] >= 2 and rev["lotti_incompleti"] == 1 and rev["lotti_falliti"] == rev["lotti"] - 1
    assert rev["errori"][0] == f"gruppo 1 di {rev['lotti']}: 2 revisioni su 5 problemi (il modello ha saltato o " \
                               "sbagliato alcune voci)"
    assert f"nessuna revisione valida (risposta tagliata al limite di {SC.MAX_TOKEN_REVISIONE} token)" in rev["errori"][1]
    assert motori.AVVISO_RISPOSTA_TAGLIATA not in fine["avvisi"]           # niente «Scrivi continua»
    avviso = next(a for a in fine["avvisi"] if a.startswith("La revisione del modello non è riuscita per"))
    assert "gruppo 1 di" in avviso and "tagliata" in avviso


def test_blocchi_incollati_della_stessa_lingua_non_si_sovrascrivono(libreria):
    testo = ("```python\nimport os\ndef a(x):\n    eval(x)\n```\n\n"
             "```python\nimport pickle\n\n\n\ndef b(y):\n    pickle.loads(y)\n```\n\n"
             "```python file=app.py\nprint(1)\n```")
    s = MS.scansiona(testo, "auto", libreria)
    assert [a["nome"] for a in s.analizzati] == ["snippet_1.py", "snippet_2.py", "app.py"]
    assert set(s.testi) >= {"snippet_1.py", "snippet_2.py"}
    assert "eval(x)" in s.testi["snippet_1.py"] and "pickle.loads" in s.testi["snippet_2.py"]
    per_file = {(f["file"], f["riga"]) for f in s.finding}
    assert ("snippet_1.py", 3) in per_file and ("snippet_2.py", 6) in per_file
    # il contesto mandato al modello viene dal file giusto
    f2 = next(f for f in s.finding if f["file"] == "snippet_2.py" and f["riga"] == 6)
    assert "pickle.loads(y)" in MS.contesto(s, f2, libreria) and "eval" not in MS.contesto(s, f2, libreria)


def test_blocco_unico_senza_numero():
    assert [e.nome for e in MS.elementi_dal_testo("```python\nx = 1\n```")] == ["snippet.py"]


def test_esaurisci_generatore_aspetta_il_thread_e_finisce():
    passi = []

    def gen():
        for i in range(3):
            passi.append(i)
            yield i
    g = gen()
    next(g)
    server._esaurisci_generatore(g, 2.0)
    assert passi == [0, 1, 2]
    server._esaurisci_generatore(g, 2.0)            # già finito: torna subito


# ── 4. artefatti e archivio ──────────────────────────────────────────────────

def test_artefatti_fino_a_8_mib_e_json_grande_compatto(tmp_path):
    a = Artefatti(tmp_path)
    cid = "a" * 32
    dati = {"porte": [{"host": f"10.0.0.{i % 250}", "porta": i, "servizio": "http", "versione": "nginx"}
                      for i in range(20000)]}
    rientrato = json.dumps(dati, ensure_ascii=False, indent=2)
    assert len(rientrato) > SOGLIA_JSON_COMPATTO
    piccolo = json.dumps({"a": [1, 2]}, indent=2)
    md = "x" * (3 * 2 ** 20)                                          # 3 MiB: prima si scartava (2 MiB)
    salvati, avvisi = a.salva(cid, [{"nome": "r.json", "contenuto": rientrato}, {"nome": "p.json", "contenuto": piccolo},
                                    {"nome": "r.md", "contenuto": md}])
    assert avvisi == [] and [s["nome"] for s in salvati] == ["r.json", "p.json", "r.md"]
    percorso, _, _ = a.trova(cid, salvati[0]["id"])
    scritto = percorso.read_text(encoding="utf-8")
    assert json.loads(scritto) == dati and "\n" not in scritto and len(scritto) < len(rientrato) * 0.8
    assert salvati[0]["dimensione"] == len(scritto.encode())
    assert a.trova(cid, salvati[1]["id"])[0].read_text(encoding="utf-8") == piccolo     # sotto soglia: com'era
    assert MAX_BYTE_ARTEFATTO == 8 * 2 ** 20
    _, avvisi = a.salva(cid, [{"nome": "enorme.txt", "contenuto": "x" * (MAX_BYTE_ARTEFATTO + 1)}])
    assert avvisi and "8 MiB" in avvisi[0]


def test_json_non_valido_sopra_soglia_resta_com_e(tmp_path):
    a = Artefatti(tmp_path)
    rotto = "{" + "x" * (SOGLIA_JSON_COMPATTO + 10)
    salvati, _ = a.salva("b" * 32, [{"nome": "r.json", "contenuto": rotto}])
    assert a.trova("b" * 32, salvati[0]["id"])[0].read_text(encoding="utf-8") == rotto


def test_archivio_elenco_rilegge_solo_i_file_cambiati(tmp_path, monkeypatch):
    arch = CONV.Archivio(tmp_path)
    convs = [arch.nuova() for _ in range(5)]
    letture = []
    originale = CONV.json.loads
    monkeypatch.setattr(CONV.json, "loads", lambda s, *a, **k: letture.append(1) or originale(s, *a, **k))
    primo = arch.elenco()
    assert len(primo) == 5 and len(letture) == 5
    letture.clear()
    assert arch.elenco() == primo and letture == []                  # niente cambiato: niente letto
    time.sleep(0.01)
    arch.aggiungi(convs[2]["id"], "utente", "titolo nuovo")         # legge una volta (aggiungi)
    letture.clear()
    voci = arch.elenco()
    assert len(letture) == 1                                         # solo quella cambiata
    assert next(v for v in voci if v["id"] == convs[2]["id"])["titolo"] == "titolo nuovo"
    arch.elimina(convs[0]["id"])
    letture.clear()
    assert len(arch.elenco()) == 4 and letture == []
    # un file riscritto a mano (stessa ora, dimensione diversa) si rilegge
    p = arch.cartella / f"{convs[1]['id']}.json"
    dati = originale(p.read_text(encoding="utf-8"))
    dati["titolo"] = "cambiato a mano, più lungo"
    st = p.stat()
    p.write_text(json.dumps(dati), encoding="utf-8")
    import os
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert next(v for v in arch.elenco() if v["id"] == convs[1]["id"])["titolo"] == "cambiato a mano, più lungo"
    # le voci restituite sono copie: modificarle non sporca la cache
    arch.elenco()[0]["titolo"] = "sporco"
    assert all(v["titolo"] != "sporco" for v in arch.elenco())
