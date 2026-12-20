"""Prova di avvio (prova_avvio.py): esiti, passo indietro, persistenza, consiglio, rotte, problemi noti.

Tutto offline: il motore è una funzione finta o un httpx.MockTransport, la memoria occupata una lambda."""
import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from verice import calibrazione as C
from verice import hardware as H
from verice import motori
from verice import prova_avvio as P
from verice.motori import Motore, Scaricamento, StrumentiNonSupportati
from verice.server import crea_app

GIB = 2 ** 30
URL = "http://127.0.0.1:11434"
OLLAMA = Motore("ollama", "Ollama", URL, ["m:1"], versione="0.40.24")
FINESTRE = [32768, 16384, 8192]
JSON_BUONO = '{"porta": 8443, "cifrato": true, "gravita": "bassa"}'
CHIAMATA = [{"name": "controlla_porta", "arguments": {"host": "srv-prova", "porta": 8443}}]
MEMORIA = "Ollama: HTTP 500: b'model requires more system memory (40.1 GiB) than is available (20.0 GiB)'"


class Finto:
    """Il motore finto: `avvio(finestra, n)` → (lettura tok/s, scrittura tok/s) o un'eccezione, n = chiamate
    d'avvio già fatte a quella finestra."""

    def __init__(self, avvio=lambda f, n: (5000.0, 70.0), testo_json=JSON_BUONO, tool_calls=CHIAMATA, testo_strumenti="",
                 errore_json=None, errore_strumenti=None, vram=10.0, totale=10.0):
        self.__dict__.update(locals())
        self.chiamate, self.per_finestra = [], {}

    def chat(self, motore, modello, messaggi, *, finestra, schema_json=None, tools=None, **kw):
        passo = "json" if schema_json else "strumenti" if tools else "avvio"
        self.chiamate.append((passo, finestra))
        assert kw["temperatura"] == 0.0 and kw["timeout"] > 0 and callable(kw["traccia"])
        if passo == "json":
            if self.errore_json:
                raise self.errore_json
            return self.testo_json, {"tipo": "fine", "motivo": "stop"}
        if passo == "strumenti":
            if self.errore_strumenti:
                raise self.errore_strumenti
            return self.testo_strumenti, {"tipo": "fine", "motivo": "stop", "tool_calls": self.tool_calls}
        n = self.per_finestra[finestra] = self.per_finestra.get(finestra, 0) + 1
        lettura, scrittura = self.avvio(finestra, n - 1)
        return "riassunto", {"tipo": "fine", "motivo": "length", "token_letti": 2200, "token_generati": 128,
                             "lettura_tok_s": lettura, "tok_s": scrittura, "caricamento_ms": 3200.0 if n == 1 else 4.0}

    def in_memoria(self, motore):
        return {"modelli": [{"nome": "m:1", "size_gib": self.totale, "size_vram_gib": self.vram, "finestra": 8192}]}

    def esegui(self, finestre=FINESTRE, motore=OLLAMA, **kw):
        return list(P.prova(motore, "m:1", finestre, chat=self.chat, in_memoria=self.in_memoria, **kw))

    def esito(self, **kw):
        ev = self.esegui(**kw)[-1]
        assert ev["tipo"] == "risultato", ev
        return ev["prova"]


def _solo_sotto(limite, errore):
    def avvio(finestra, n):
        if finestra > limite:
            raise errore
        return 5000.0, 70.0
    return avvio


# ---------- esiti e passo indietro ----------

def test_tutto_bene_al_primo_tentativo():
    f = Finto()
    p = f.esito()
    assert f.chiamate == [("avvio", 32768), ("json", 32768), ("strumenti", 32768)]
    assert (p["esito"], p["json"], p["strumenti"], p["testo"]) == ("funziona", True, "ok", "Funziona.")
    assert p["finestra_provata"] == 32768 and p["finestra_max"] is p["finestra_fluida"] is None    # nessun limite noto
    assert (p["lettura_tok_s"], p["tok_s"], p["caricamento_s"], p["memoria_gib"]) == (5000.0, 70.0, 3.2, 10.0)


def test_memoria_insufficiente_scende_di_finestra():
    f = Finto(_solo_sotto(16384, RuntimeError(MEMORIA)))
    p = f.esito()
    assert f.chiamate == [("avvio", 32768), ("avvio", 16384), ("json", 16384), ("strumenti", 16384)]
    assert (p["esito"], p["finestra_max"], p["finestra_fluida"]) == ("funziona", 16384, None)
    assert p["tentativi"][0] == {"finestra": 32768, "esito": "non_parte", "causa": "memoria", "motivo": MEMORIA}
    assert "conversazioni più corte" in p["testo"]


def test_memoria_insufficiente_a_ogni_finestra():
    f = Finto(_solo_sotto(0, RuntimeError("CUDA out of memory")))
    p = f.esito()
    assert [c[1] for c in f.chiamate] == FINESTRE and p["esito"] == "non_parte"
    assert p["json"] is None and p["strumenti"] is None and "memoria" in p["testo"]


@pytest.mark.parametrize("errore, causa", [
    (RuntimeError("Ollama: HTTP 500: unknown model architecture: 'qwen9'"), "motore"),
    (httpx.ReadTimeout("lento"), "tempo")])
def test_un_errore_che_la_finestra_non_ripara_non_fa_altri_tentativi(errore, causa):
    f = Finto(_solo_sotto(0, errore))
    p = f.esito()
    assert f.chiamate == [("avvio", 32768)]
    assert (p["esito"], p["tentativi"][0]["causa"]) == ("non_parte", causa) and p["testo"].startswith("Non parte")


def test_lento_in_parte_fuori_dalla_vram_scende_di_finestra():
    f = Finto(lambda fin, n: (5000.0, 70.0 if fin == 8192 else 5.0), vram=8.0)
    p = f.esito()
    assert [c for c in f.chiamate if c[0] == "avvio"] == [("avvio", 32768)] * 2 + [("avvio", 16384)] * 2 + [("avvio", 8192)]
    # Parte anche a 32k: il limite è solo per la chat, il rapporto può andare piano.
    assert (p["esito"], p["finestra_max"], p["finestra_fluida"]) == ("funziona", None, 8192)
    assert "restare veloce" in p["testo"]


def test_se_rimpicciolire_non_serve_non_si_limita_la_chat():
    p = Finto(lambda fin, n: (5000.0, 5.0), vram=8.0).esito()
    assert (p["esito"], p["finestra_max"], p["finestra_fluida"]) == ("lento", None, None)


@pytest.mark.parametrize("vram", [0.0, 10.0, None])
def test_lento_per_altri_motivi_non_tocca_la_finestra(vram):
    """Solo processore, tutto già in VRAM, o non si sa: una finestra più piccola non lo accelera."""
    f = Finto(lambda fin, n: (40.0, 20.0), vram=vram)
    p = f.esito()
    assert {c[1] for c in f.chiamate} == {32768} and p["esito"] == "lento" and "lento" in p["testo"]


def test_un_avvio_a_freddo_non_fa_sembrare_lento_il_modello():
    """Misure vere del 18/12 (gemma4:12b, RTX 5080, prima esecuzione dopo l'aggiornamento di Ollama)."""
    f = Finto(lambda fin, n: (44.1, 7.0) if n == 0 else (3597.23, 73.21), vram=8.0)
    p = f.esito()
    assert [c[0] for c in f.chiamate] == ["avvio", "avvio", "json", "strumenti"]
    assert (p["esito"], p["lettura_tok_s"], p["tok_s"]) == ("funziona", 3597.23, 73.21)
    assert p["caricamento_s"] == 3.2 and p["prima_misura"] == {"lettura_tok_s": 44.1, "tok_s": 7.0}


def test_la_seconda_misura_che_fallisce_lascia_la_prima():
    def avvio(fin, n):
        if n:
            raise RuntimeError("crash")
        return 40.0, 20.0
    assert Finto(avvio).esito()["lettura_tok_s"] == 40.0


def test_i_prompt_di_misura_non_condividono_il_prefisso():
    visti = []
    f = Finto(lambda fin, n: (40.0, 20.0))
    chat = f.chat
    f.chat = lambda m, n, messaggi, **kw: (visti.append(messaggi[0]["content"]), chat(m, n, messaggi, **kw))[1]
    f.esegui()
    f.esegui()
    diari = [v.splitlines()[0] for v in visti if v.startswith("Diario")]
    assert len(diari) == len(set(diari)) == 4


def test_motore_openai_un_solo_tentativo_e_nessun_giudizio_senza_i_suoi_tempi():
    lm = Motore("openai", "LM Studio", "http://127.0.0.1:1234", ["m:1"])
    f = Finto(lambda fin, n: (None, 3.0))          # 3 tok/s sul tempo totale, caricamento compreso
    p = f.esito(motore=lm)
    assert f.chiamate[0] == ("avvio", None) and p["esito"] == "funziona" and p["tok_s"] is None
    assert Finto(lambda fin, n: (900.0, 3.0)).esito(motore=lm)["esito"] == "lento"      # llama-server li dichiara


def test_server_spento_non_dice_niente_del_modello(tmp_path):
    ev = Finto(_solo_sotto(0, httpx.ConnectError("rifiutata"))).esegui(cartella=tmp_path)
    assert ev[-1]["tipo"] == "errore" and not C.percorso(tmp_path).exists()


# ---------- JSON e strumenti ----------

@pytest.mark.parametrize("testo, passa", [
    (JSON_BUONO, True), ("Penso che vada bene.", False), ("```json\n" + JSON_BUONO + "\n```", False), ("[1]", False),
    ('{"porta": 8443, "cifrato": true}', False), ('{"porta": "8443", "cifrato": true, "gravita": "alta"}', False),
    ('{"porta": true, "cifrato": true, "gravita": "alta"}', False),
    ('{"porta": 1, "cifrato": true, "gravita": "enorme"}', False)])
def test_json_fuori_schema(testo, passa):
    p = Finto(testo_json=testo).esito()
    assert p["json"] is passa and bool(p["json_motivo"]) is not passa
    assert p["esito"] == "funziona" and ("formati richiesti" in p["testo"]) is not passa


def test_json_con_ripiego_del_motore_o_errore_conta_come_fallito():
    assert P.valuta_json(JSON_BUONO, {"schema_fallback": True})[0] is False
    assert Finto(errore_json=RuntimeError("HTTP 500")).esito()["json"] is False


@pytest.mark.parametrize("chiamate, testo, atteso", [
    (CHIAMATA, "", "ok"),
    ([], '<tool_call>{"name": "controlla_porta", "arguments": {"porta": 8443}}</tool_call>', "template_rotto"),
    ([{"name": "controlla_porta", "arguments": '{"host": "srv'}], "", "template_rotto"),
    ([], "La porta sembra chiusa.", "non_chiamato"),
    ([{"name": "controlla_porta", "arguments": {"host": "srv-prova", "porta": 80}}], "", "argomenti_errati"),
    ([{"name": "altro", "arguments": CHIAMATA[0]["arguments"]}], "", "argomenti_errati")])
def test_esiti_degli_strumenti(chiamate, testo, atteso):
    p = Finto(tool_calls=chiamate, testo_strumenti=testo).esito()
    assert p["strumenti"] == atteso and p["esito"] == "funziona"


def test_modello_senza_strumenti_non_e_un_difetto():
    p = Finto(errore_strumenti=StrumentiNonSupportati("no")).esito()
    assert p["strumenti"] == "non_supportati" and p["testo"] == "Funziona."
    assert Finto(errore_strumenti=RuntimeError("500")).esito()["strumenti"] == "errore"


# ---------- finestre ----------

def test_finestre_da_provare():
    si = lambda f: True
    assert P.finestre_da_provare(si) == FINESTRE
    assert P.finestre_da_provare(si, 20000) == [16384, 8192] and P.finestre_da_provare(si, 4096) == [4096]
    assert P.finestre_da_provare(lambda f: f < 20000) == [16384, 8192]      # quelle escluse dalla stima non si caricano
    assert P.finestre_da_provare(lambda f: False) == []


# ---------- annullamento ----------

@pytest.mark.parametrize("passo", ["avvio", "json", "strumenti"])
def test_annullare_ferma_subito_e_non_salva_niente(tmp_path, passo):
    controllo, f = Scaricamento(), Finto()
    chat = f.chat

    def annulla(m, n, messaggi, *, finestra, **kw):
        esito = chat(m, n, messaggi, finestra=finestra, **kw)
        if f.chiamate[-1][0] == passo:
            controllo.annulla()
            raise httpx.ReadError("chiusa")         # è ciò che si vede quando il socket si chiude
        return esito
    f.chat = annulla
    ev = f.esegui(cartella=tmp_path, controllo=controllo)
    assert ev[-1] == {"tipo": "annullato", "modello": "m:1"} and f.chiamate[-1][0] == passo
    assert not C.percorso(tmp_path).exists()


# ---------- persistenza ----------

CONF = {"digest": "sha256:a", "motore": "ollama", "versione": "0.40.24", "kv": "q8_0", "hardware": "RTX, 16 GiB, RAM 62 GiB"}


def test_la_prova_non_tocca_punteggi_e_digest_della_calibrazione(tmp_path):
    C.scrivi_voce(tmp_path, "m:1", {"json": 100, "codice": 75, "fedelta": 90}, digest="sha256:vecchio")
    Finto().esito(cartella=tmp_path, configurazione=CONF)
    v = C.voce(tmp_path, "M:1")
    assert v["digest"] == "sha256:vecchio" and v["json"] == 100 and C.stato_voce(v, "sha256:a") == "stantio"
    assert C.prova_avvio_di(v, CONF)["esito"] == "funziona" and v["prova_avvio"]["aggiornato"]
    C.scrivi_voce(tmp_path, "m:1", {"json": 50}, digest="sha256:a")           # e viceversa
    assert C.prova_avvio_di(C.voce(tmp_path, "m:1"), CONF)["esito"] == "funziona"
    assert not list(tmp_path.glob(".calibrazione-*"))


def test_una_prova_da_sola_non_e_una_calibrazione(tmp_path):
    Finto().esito(cartella=tmp_path, configurazione=CONF)
    assert C.stato_voce(C.voce(tmp_path, "m:1"), "sha256:a") == "non_calibrato"


def test_quando_scade(tmp_path):
    Finto().esito(cartella=tmp_path, configurazione=CONF)
    v = C.voce(tmp_path, "m:1")
    assert C.prova_avvio_di(v, CONF)["da_riprovare"] is False
    for k in ("digest", "motore", "kv", "hardware"):
        assert C.prova_avvio_di(v, {**CONF, k: "altro"}) is None
        assert C.prova_avvio_di(v, {**CONF, k: ""})                           # ignoto: non si può dire che sia cambiato
    assert C.prova_avvio_di(v, {**CONF, "versione": "0.40.25"})["da_riprovare"] is True


@pytest.mark.parametrize("guasto", [None, 3, [], {}, {"esito": "boh"}, {"finestra_max": "8192"}, {"finestra_max": -1},
                                    {"finestra_fluida": True}, {"configurazione": None}, {"tentativi": [3]},
                                    {"versione_prova": 99}])
def test_una_prova_rovinata_vale_come_nessuna_prova(tmp_path, guasto):
    Finto().esito(cartella=tmp_path, configurazione=CONF)
    v = C.voce(tmp_path, "m:1")
    v["prova_avvio"] = {**v["prova_avvio"], **guasto} if isinstance(guasto, dict) and guasto else guasto
    assert C.prova_avvio_di(v, CONF) is None
    assert C.prova_avvio_di(None, CONF) is None and C.prova_avvio_di({}, CONF) is None


# ---------- motori: tempi dichiarati e finestra massima ----------

def _ollama_finto(registro, **done):
    def gestore(r):
        registro.append(json.loads(r.content))
        return httpx.Response(200, content=json.dumps({"message": {"content": "ciao"}, "done": True, "done_reason": "stop",
                                                       "prompt_eval_count": 2000, "eval_count": 50, **done}))
    return httpx.Client(transport=httpx.MockTransport(gestore))


def test_la_fine_porta_lettura_e_caricamento_solo_se_dichiarati():
    m, msg = Motore("ollama", "Ollama", URL), [{"role": "user", "content": "x"}]
    _, fine = motori.chat_completa(m, "m", msg, client=_ollama_finto([], prompt_eval_duration=500_000_000, load_duration=2_000_000_000))
    assert fine["lettura_tok_s"] == 4000.0 and fine["caricamento_ms"] == 2000.0
    _, fine = motori.chat_completa(m, "m", msg, client=_ollama_finto([], prompt_eval_duration=0, load_duration="x"))
    assert "lettura_tok_s" not in fine and "caricamento_ms" not in fine


def test_la_finestra_massima_vale_per_il_suo_modello_e_per_ogni_chiamata():
    m, msg, corpi = Motore("ollama", "Ollama", URL, finestre_massime={"a:1": 16384}), [{"role": "user", "content": "x"}], []
    for nome, chiesta in (("A:1", 32768), ("a:1", 8192), ("b:1", 32768)):
        _, fine = motori.chat_completa(m, nome, msg, finestra=chiesta, client=_ollama_finto(corpi))
        assert fine["finestra"] == corpi[-1]["options"]["num_ctx"]
    assert [c["options"]["num_ctx"] for c in corpi] == [16384, 8192, 32768]


# ---------- consiglio ----------

HW = {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 62.0, "ram_libera_gib": 40.0,
      "gpu": [{"nome": "RTX", "vram_gib": 15.92, "vram_libera_gib": 15.0, "fonte": "nvidia-smi"}],
      "memoria_unificata": False, "disco_libero_gib": 500.0}


def _m(nome, gb, prova=None):
    return {"nome": nome, "dimensione": int(gb * 1e9), "info": {}, **({"prova": prova} if prova else {})}


def _p(**k):
    return {"esito": "funziona", "finestra_max": None, "finestra_fluida": None, "json": True, "strumenti": "ok", **k}


def _scelte(*modelli, cat=None):
    return {c["compito"]: c for c in H.consiglia(HW, list(modelli), "q8_0", cat)["compiti"]}


def test_senza_prova_o_con_prova_buona_il_consiglio_non_cambia():
    base = _scelte(_m("gemma4:12b", 7.6), _m("qwen3.5:9b", 6.6))
    for prova in (_p(), _p(esito="lento"), _p(strumenti="template_rotto"), _p(finestra_fluida=8192)):
        assert _scelte(_m("gemma4:12b", 7.6, prova), _m("qwen3.5:9b", 6.6)) == base


def test_chi_non_parte_lascia_il_posto_a_ogni_compito():
    assert _scelte(_m("gemma4:12b", 7.6), _m("qwen3.5:9b", 6.6))["chat"]["modello"] == "gemma4:12b"
    c = _scelte(_m("gemma4:12b", 7.6, _p(esito="non_parte")), _m("qwen3.5:9b", 6.6))
    assert {x["modello"] for x in c.values()} == {"qwen3.5:9b"} and "Attenzione" not in c["chat"]["nota"]


@pytest.mark.parametrize("prova, toccati", [
    (_p(json=False), {"sicurezza_analisi", "rapporto"}),
    (_p(finestra_max=16384), {"rapporto"}),
    (_p(finestra_max=8192), {"rapporto", "codice", "sicurezza_analisi"})])
def test_la_bocciatura_vale_solo_per_il_compito_che_ne_soffre(prova, toccati):
    bocciati = {c for c in H.CONTESTO_COMPITO if H._bocciato(prova, c)}
    attesi = toccati | {c for c, f in H.CONTESTO_COMPITO.items() if prova["finestra_max"] and f > prova["finestra_max"]}
    assert bocciati == attesi and toccati <= bocciati and "chat" not in bocciati


def test_se_c_e_solo_lui_si_usa_lo_stesso_e_lo_si_dice():
    c = _scelte(_m("gemma4:12b", 7.6, _p(esito="non_parte")))
    assert c["chat"]["modello"] == "gemma4:12b" and "Attenzione: nella prova di avvio" in c["chat"]["nota"]


def test_l_ordine_scelto_a_mano_resta_quello():
    cat = {**H._cat(None), "personalizzati": {"chat"}}
    c = _scelte(_m("gemma4:12b", 7.6, _p(esito="non_parte")), _m("qwen3.5:9b", 6.6), cat=cat)
    assert c["chat"]["modello"] == "gemma4:12b" and c["sicurezza_report"]["modello"] == "qwen3.5:9b"


# ---------- problemi noti ----------

def test_ogni_problema_noto_ha_fonte_ufficiale_e_data():
    problemi = P.leggi_problemi()
    assert len(problemi) == len({p["id"] for p in problemi}) >= 7
    for p in problemi:
        assert p["fonte"] == f"Note di rilascio di Ollama, v{p['corretto_in']}"
        assert len(p["verificato_il"]) == 10 and p["effetto"] in ("json", "strumenti")


def _avvisi(versione, *modelli, capacita=("completion", "thinking")):
    m = Motore("ollama", "Ollama", URL, list(modelli), versione=versione)
    return {a["id"]: a["modelli"] for a in P.avvisi_motore(m, lambda n: list(capacita))}


def test_avviso_sotto_la_versione_corretta_e_non_da_li_in_su():
    assert _avvisi("0.31.1", "qwen3.5:9b", "gemma4:12b") == {"schema-ignorato-ragionamento": ["qwen3.5:9b"],
                                                           "strumenti-gemma4": ["gemma4:12b"]}
    for versione in ("0.31.2", "0.31.10", "1.0.0"):
        assert _avvisi(versione, "qwen3.5:9b") == {}
    for versione in ("", "dev", None):                  # non si sa: non si accusa
        assert _avvisi(versione, "qwen3.5:9b") == {}
    assert _avvisi("0.31.1", "devstral-small-2:24b", capacita=("completion",)) == {}
    assert "strumenti-nemotron-bolt" in _avvisi("0.40.22", "hf.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB:Q4_K_M")


def test_il_testo_dice_che_cosa_fare():
    a, = P.avvisi_motore(Motore("ollama", "Ollama", URL, ["qwen3.5:9b"], versione="0.31.1"), lambda n: ["thinking"])
    assert a["testo"].startswith("Aggiorna Ollama: hai la 0.31.1, serve la 0.31.2 o una più recente.")


@pytest.mark.parametrize("contenuto", ["", "{", "[]", '{"problemi": [{"id": "x"}]}', '{"problemi": 3}'])
def test_file_dei_problemi_rovinato(tmp_path, contenuto):
    f = tmp_path / "p.json"
    f.write_text(contenuto, encoding="utf-8")
    assert P.leggi_problemi(f) == [] and P.leggi_problemi(tmp_path / "no.json") == []


# ---------- rotte ----------

T = {"X-Verice": "1"}


def _app(tmp_path, finto, monkeypatch, modelli=(("gemma4:12b", 7.6), ("qwen3.5:9b", 6.6)), versione="0.40.24", hw=HW, **kw):
    from verice import server
    motore = Motore("ollama", "Ollama", URL, [n for n, _ in modelli], {n: int(g * 1e9) for n, g in modelli},
                    digests={n: "sha256:" + n for n, _ in modelli}, versione=versione)
    monkeypatch.setattr(server, "_chat_completa_server", finto.chat)
    scaricati = []
    app = crea_app(tmp_path / "c", scopri_motori=lambda: [motore], docker=False, rileva_hardware=lambda: hw,
                   info=lambda m, n: {"verice.capabilities": ["completion", "thinking"]}, rileva_kv=lambda: {"tipo": "q8_0"},
                   in_memoria=finto.in_memoria, scarica=lambda *a, **k: scaricati.append(a) or iter(()), **kw)
    return TestClient(app, base_url="http://127.0.0.1:7870", headers=T), scaricati


def _eventi(r):
    assert r.status_code == 200, r.text
    return [json.loads(p[5:]) for p in r.text.split("\n\n") if p.startswith("data:")]


def test_api_prova_salva_e_si_rilegge(tmp_path, monkeypatch):
    c, _ = _app(tmp_path, Finto(), monkeypatch)
    ev = _eventi(c.post("/api/modelli/prova", json={"modello": "gemma4:12b"}))
    assert [e["tipo"] for e in ev] == ["progresso"] * 3 + ["risultato"] and "alternativa" not in ev[-1]
    d = c.get("/api/modelli/calibrazione").json()
    voci = {v["nome"]: v["prova"] for v in d["modelli"]}
    assert voci["gemma4:12b"]["testo"] == "Funziona." and voci["qwen3.5:9b"] is None and d["in_corso"] is None
    assert "configurazione" not in voci["gemma4:12b"]


def test_api_un_modello_che_non_parte_cede_il_posto_a_uno_installato(tmp_path, monkeypatch):
    c, scaricati = _app(tmp_path, Finto(_solo_sotto(0, RuntimeError(MEMORIA))), monkeypatch)
    assert c.get("/api/vestiti").json()["vestiti"][0]["modello_auto"]["nome"] == "gemma4:12b"
    ev = _eventi(c.post("/api/modelli/prova", json={"modello": "gemma4:12b"}))
    assert ev[-1]["prova"]["esito"] == "non_parte" and ev[-1]["alternativa"] == {"installato": "qwen3.5:9b"}
    assert c.get("/api/vestiti").json()["vestiti"][0]["modello_auto"]["nome"] == "qwen3.5:9b"
    assert scaricati == []


def test_api_senza_altri_modelli_propone_un_download_e_non_lo_avvia(tmp_path, monkeypatch):
    c, scaricati = _app(tmp_path, Finto(_solo_sotto(0, RuntimeError(MEMORIA))), monkeypatch, modelli=[("gemma4:12b", 7.6)])
    alt = _eventi(c.post("/api/modelli/prova", json={"modello": "gemma4:12b"}))[-1]["alternativa"]
    assert alt["da_scaricare"]["tag"] in H.CATALOGO_DOWNLOAD and alt["da_scaricare"]["byte"] < 7.6e9
    assert scaricati == []


def test_api_non_carica_cio_che_la_stima_esclude(tmp_path, monkeypatch):
    f = Finto()
    c, _ = _app(tmp_path, f, monkeypatch, modelli=[("gemma4:12b", 7.6), ("enorme:400b", 240.0)])
    ev = _eventi(c.post("/api/modelli/prova", json={"modello": "enorme:400b"}))
    assert [e["tipo"] for e in ev] == ["non_provato"] and f.chiamate == []
    assert ev[0]["alternativa"] == {"installato": "gemma4:12b"}


def test_api_rifiuti(tmp_path, monkeypatch):
    c, _ = _app(tmp_path, Finto(), monkeypatch, modelli=[("gemma4:12b", 7.6), ("nomic-embed-text:latest", 0.3)])
    posta = lambda **k: c.post("/api/modelli/prova", json=k).status_code
    assert posta(modello="assente:1b") == 404 and posta(modello="nomic-embed-text") == 400
    assert posta(modello="gemma4:12b", motore_url="http://esempio.test:11434") == 400
    assert posta() == 422
    assert c.post("/api/modelli/prova", json={"modello": "gemma4:12b"}, headers={"X-Verice": ""}).status_code == 403


def test_una_prova_per_volta_e_un_messaggio_la_ferma(tmp_path, monkeypatch):
    """La prova è ferma dentro una chiamata al motore: un messaggio in chat la annulla, senza salvarla."""
    from verice import server
    dentro, f = threading.Event(), Finto()
    stato = {}

    def chat(m, n, messaggi, *, traccia, **kw):
        stato["controllo"] = traccia.__self__
        dentro.set()
        assert stato["controllo"].annullato.wait(10), "il messaggio non ha fermato la prova"
        raise httpx.ReadError("chiusa")
    f.chat = chat
    c, _ = _app(tmp_path, f, monkeypatch)
    monkeypatch.setattr(server, "chat_stream", lambda *a, **k: iter(
        [{"tipo": "testo", "testo": "ciao"}, {"tipo": "fine", "motivo": "stop", "finestra": 8192, "avvisi": []}]))
    esiti = []
    t = threading.Thread(target=lambda: esiti.extend(_eventi(c.post("/api/modelli/prova", json={"modello": "gemma4:12b"}))))
    t.start()
    assert dentro.wait(10)
    assert c.post("/api/modelli/prova", json={"modello": "qwen3.5:9b"}).status_code == 409
    assert c.post("/api/modelli/calibra", json={}).status_code == 409
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    assert c.post("/api/chat", json={"conversazione": cid, "testo": "ciao"}).status_code == 200
    t.join(10)
    assert esiti[-1]["tipo"] == "annullato" and C.leggi(tmp_path / "c")["modelli"] == {}
    for _ in range(50):                                   # il posto torna libero
        if c.get("/api/modelli/calibrazione").json()["in_corso"] is None:
            break
        time.sleep(0.02)
    else:
        pytest.fail("la prova annullata risulta ancora in corso")


def test_la_nuova_prova_non_eredita_i_limiti_della_vecchia(tmp_path, monkeypatch):
    c, _ = _app(tmp_path, Finto(_solo_sotto(8192, RuntimeError(MEMORIA))), monkeypatch)
    prova = lambda: _eventi(c.post("/api/modelli/prova", json={"modello": "gemma4:12b"}))[-1]["prova"]
    assert prova()["finestra_max"] == 8192
    f, visti = Finto(), []
    from verice import server
    monkeypatch.setattr(server, "_chat_completa_server",
                        lambda m, *a, **k: (visti.append(m.finestre_massime), f.chat(m, *a, **k))[1])
    assert prova()["finestra_max"] is None and visti[0] == {}


@pytest.mark.parametrize("prova, lungo, attesa", [
    (_p(), 24000, 16384), (_p(finestra_fluida=8192), 16000, 8192),
    (_p(finestra_fluida=8192), 40000, 32768),      # non ci sta: si sale lo stesso, meglio lento che tagliato
    (_p(finestra_max=8192), 40000, 8192)])         # oltre non parte: limite rigido
def test_la_chat_rispetta_le_finestre_della_prova(tmp_path, monkeypatch, prova, lungo, attesa):
    from verice import server
    c, _ = _app(tmp_path, Finto(), monkeypatch)
    c.post("/api/modelli/prova", json={"modello": "gemma4:12b"})
    conf = C.voce(tmp_path / "c", "gemma4:12b")["prova_avvio"]["configurazione"]
    C.salva_prova_avvio(tmp_path / "c", "gemma4:12b", {**prova, "tentativi": [], "configurazione": conf})
    viste = []

    def chat_stream(motore, modello, messaggi, *, finestra=None, **k):
        viste.append((finestra, dict(motore.finestre_massime)))
        yield {"tipo": "testo", "testo": "ciao"}
        yield {"tipo": "fine", "motivo": "stop", "finestra": finestra, "avvisi": []}
    monkeypatch.setattr(server, "chat_stream", chat_stream)
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    r = c.post("/api/chat", json={"conversazione": cid, "testo": "a" * lungo, "modello": "gemma4:12b",
                                  "motore_tipo": "ollama", "motore_url": URL})
    assert r.status_code == 200 and viste[0][0] == attesa
    assert viste[0][1] == ({"gemma4:12b": prova["finestra_max"]} if prova["finestra_max"] else {})


def test_avvisi_del_motore_nello_stato(tmp_path, monkeypatch):
    c, _ = _app(tmp_path, Finto(), monkeypatch, versione="0.31.1")
    for rotta in ("/api/stato", "/api/hardware"):
        assert "schema-ignorato-ragionamento" in {a["id"] for a in c.get(rotta).json()["avvisi_motore"]}
    c, _ = _app(tmp_path, Finto(), monkeypatch)
    assert c.get("/api/stato").json()["avvisi_motore"] == []
