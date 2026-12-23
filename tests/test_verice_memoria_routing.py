"""
Gestione della memoria dei modelli (scarico a mano, alla chiusura e al cambio modello, keep_alive)
e scelta automatica del modello per compito (5 profili, giudice indipendente di AI Pentester).

Tutto offline: Ollama è un httpx.MockTransport o una funzione finta passata a crea_app; il
modello dei vestiti è una funzione finta al posto di chat_stream / chat_completa.
"""
import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from verice import __main__ as avvio
from verice import hardware as H
from verice import motori
from verice import server
from verice import vestiti as V
from verice.server import MemoriaSessione, crea_app
from verice.vestiti.ai_pentester import pentester as P

GIB = 2 ** 30
URL = "http://127.0.0.1:11434"
A, B = "gemma4:26b-a4b-it-qat", "qwen3.5:9b"
TRE = ["gemma4:12b", B, A]


def _client(gestore):
    return httpx.Client(transport=httpx.MockTransport(gestore))


def _ollama(*modelli):
    return motori.Motore("ollama", "Ollama", URL, list(modelli),
                         {m: H.CATALOGO_DOWNLOAD[m]["byte"] for m in modelli if m in H.CATALOGO_DOWNLOAD})


LMSTUDIO = motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234", ["qwen"])


def _gpu(vram, ram=64.0):
    return {"sistema": "Linux", "cpu": "x", "thread": 16, "ram_gib": ram, "ram_libera_gib": ram / 2,
            "gpu": [{"nome": "NVIDIA GeForce RTX", "vram_gib": vram, "vram_libera_gib": vram, "fonte": "nvidia-smi"}],
            "memoria_unificata": False, "disco_libero_gib": 100.0}


def _mac(ram):
    return {"sistema": "Darwin", "cpu": "Apple M5 Pro", "thread": 12, "ram_gib": ram, "ram_libera_gib": ram / 3,
            "gpu": [], "memoria_unificata": True, "memoria_gpu_gib": H.budget_unificata(ram), "disco_libero_gib": 100.0}


def _info(motore, nome):
    return H.CATALOGO_DOWNLOAD.get(nome, {}).get("info") or {}


def _eventi(r):
    return [json.loads(x[5:]) for x in r.text.split("\n\n") if x.startswith("data:")]


# ── motori: /api/ps, scarico, keep_alive ─────────────────────────────────────

PS = {"models": [
    {"name": A, "model": A, "size": int(17.2 * GIB), "size_vram": int(14.1 * GIB),
     "expires_at": "2318-01-01T00:00:00.123456789+01:00"},
    {"name": "gemma4:e4b", "model": "gemma4:e4b", "size": int(8.5 * GIB), "size_vram": int(8.5 * GIB),
     "expires_at": "2026-12-08T12:00:00Z"},
    {"name": "", "size": 1}, "rotto"]}


def test_modelli_in_memoria_da_api_ps():
    viste = []

    def gestore(req):
        viste.append((req.method, req.url.path))
        return httpx.Response(200, json=PS)

    s = motori.modelli_in_memoria(_ollama(), client=_client(gestore))
    assert viste == [("GET", "/api/ps")]
    assert s["gestibile"] and s["raggiungibile"]
    assert [m["nome"] for m in s["modelli"]] == [A, "gemma4:e4b"]        # voci rotte scartate
    a = s["modelli"][0]
    assert a["size_gib"] == pytest.approx(17.2, abs=0.01) and a["size_vram_gib"] == pytest.approx(14.1, abs=0.01)
    assert a["scadenza"].startswith("2318") and a["secondi_rimasti"] > 10 ** 9


def test_modelli_in_memoria_con_ollama_spento_o_lm_studio_senza_errori():
    def spento(req):
        raise httpx.ConnectError("rifiutata", request=req)

    assert motori.modelli_in_memoria(_ollama(), client=_client(spento)) == \
        {"gestibile": True, "raggiungibile": False, "modelli": []}
    assert motori.modelli_in_memoria(_ollama(), client=_client(lambda r: httpx.Response(200, text="non json"))) == \
        {"gestibile": True, "raggiungibile": False, "modelli": []}
    nessuna = _client(lambda r: pytest.fail("LM Studio non va interrogato"))
    assert motori.modelli_in_memoria(LMSTUDIO, client=nessuna) == {"gestibile": False, "raggiungibile": True, "modelli": []}


def test_modelli_in_memoria_rifiuta_url_non_locali():
    from verice.locale import URLNonLocaleError
    m = _ollama()
    m.url = "http://10.0.0.5:11434"
    with pytest.raises(URLNonLocaleError):
        motori.modelli_in_memoria(m)


def test_scarica_modello_manda_keep_alive_zero():
    corpi = []

    def gestore(req):
        corpi.append((req.url.path, json.loads(req.content)))
        return httpx.Response(200, json={"model": A, "done": True, "done_reason": "unload"})

    assert motori.scarica_modello(_ollama(), A, client=_client(gestore)) == {"ok": True, "modello": A, "motivo": ""}
    assert corpi == [("/api/generate", {"model": A, "keep_alive": 0, "stream": False})]


@pytest.mark.parametrize("gestore, ok, parola", [
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError("no", request=r)), False, "non risponde"),
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("lento", request=r)), False, "in tempo"),
    (lambda r: httpx.Response(404, json={"error": "model not found"}), True, "non era in memoria"),
    (lambda r: httpx.Response(500, text="boh"), False, "HTTPStatusError"),
])
def test_scarica_modello_non_solleva_mai(gestore, ok, parola):
    esito = motori.scarica_modello(_ollama(), A, client=_client(gestore))
    assert esito["ok"] is ok and parola in esito["motivo"]


def test_scarica_modello_lm_studio_e_nome_non_valido():
    nessuna = _client(lambda r: pytest.fail("nessuna richiesta"))
    e = motori.scarica_modello(LMSTUDIO, "qwen", client=nessuna)
    assert not e["ok"] and "LM Studio" in e["motivo"]
    assert not motori.scarica_modello(_ollama(), "", client=nessuna)["ok"]
    assert not motori.scarica_modello(_ollama(), "a\nb", client=nessuna)["ok"]


def _corpo_chat(motore, **kw):
    corpi = []

    def gestore(req):
        corpi.append(json.loads(req.content))
        if req.url.path == "/api/chat":
            return httpx.Response(200, text=json.dumps({"message": {"content": "ok"}, "done": True,
                                                        "done_reason": "stop", "prompt_eval_count": 5,
                                                        "eval_count": 1}) + "\n")
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
                                        "data: [DONE]\n\n")

    testo, _ = motori.chat_completa(motore, "m", [{"role": "user", "content": "ciao"}], client=_client(gestore), **kw)
    assert testo == "ok"
    return corpi[0]


@pytest.mark.parametrize("sul_motore, esplicito, atteso", [
    (None, None, "assente"), ("2m", None, "2m"), ("5m", "10m", "10m"), (-1, None, -1), (None, "-1m", "-1m"),
])
def test_keep_alive_nelle_chiamate_ollama(sul_motore, esplicito, atteso):
    m = _ollama()
    m.keep_alive = sul_motore
    corpo = _corpo_chat(m, **({"keep_alive": esplicito} if esplicito else {}))
    assert corpo.get("keep_alive", "assente") == atteso


def test_keep_alive_non_va_alle_api_openai():
    m = motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234", keep_alive="2m")
    assert "keep_alive" not in _corpo_chat(m)


@pytest.mark.parametrize("scelta, ollama", [("2m", "2m"), ("5m", "5m"), ("10m", "10m"), ("-1", -1),
                                            ("1h", None), (None, None), ("", None)])
def test_keep_alive_ammessi(scelta, ollama):
    assert motori.keep_alive_ollama(scelta) == ollama


@pytest.mark.parametrize("hw, atteso", [
    (_mac(24), "2m"), (_mac(16), "2m"), (_mac(36), "5m"),
    (_gpu(8), "2m"), (_gpu(16), "5m"), ({"ram_gib": 16.0, "gpu": [], "memoria_unificata": False}, "2m"),
])
def test_keep_alive_predefinito_per_macchina(hw, atteso):
    assert H.keep_alive_predefinito(hw) == atteso


# ── scarico alla chiusura ────────────────────────────────────────────────────

def test_memoria_sessione_scarica_i_modelli_usati_una_volta_sola():
    chiamate = []
    mem = MemoriaSessione(lambda motori_, modelli, timeout: chiamate.append((motori_, modelli, timeout)) or
                          [{"ok": True, "modello": n} for _, n in modelli])
    mem.registra(_ollama(), A)
    mem.registra(_ollama(), A)
    mem.registra(_ollama(), B)
    mem.registra(LMSTUDIO, "qwen")                          # LM Studio: non gestibile, non si registra
    assert mem.usati() == [(URL, A), (URL, B)]
    esiti = mem.scarica_usati(timeout=2.0)
    assert [e["modello"] for e in esiti] == [A, B]
    (motori_, modelli, timeout), = chiamate
    assert [m.url for m in motori_] == [URL] and modelli == [(URL, A), (URL, B)] and timeout == 2.0
    assert mem.scarica_usati() == [] and len(chiamate) == 1


def test_chiusura_stampa_i_modelli_liberati_e_non_solleva():
    righe = []
    mem = MemoriaSessione(lambda m, modelli, timeout: [{"ok": True, "modello": n} for _, n in modelli])
    mem.registra(_ollama(), A)
    avvio.libera_alla_chiusura(mem, stampa=righe.append)
    assert righe == [f"Memoria liberata: {A}."]

    class Rotta:
        def scarica_usati(self, timeout):
            raise RuntimeError("Ollama esploso")

    assert avvio.libera_alla_chiusura(Rotta(), stampa=righe.append) == []


def test_chiusura_resta_immediata_con_ollama_lento():
    sblocca = threading.Event()

    def lenta(motore, nome, timeout):
        sblocca.wait(5)
        return {"ok": True, "modello": nome}

    inizio = time.monotonic()
    esiti = motori.scarica_tutti([_ollama()], [(URL, A), (URL, B)], timeout=0.4, scarica=lenta)
    sblocca.set()
    assert time.monotonic() - inizio < 1.5
    assert [e["ok"] for e in esiti] == [False, False] and "tempo" in esiti[0]["motivo"]


def test_chiusura_con_ollama_spento_vero_non_attende():
    """Porta chiusa sul loopback: niente attese lunghe (connect 0,5 s al massimo)."""
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]                           # libera e chiusa dopo il with
    m = motori.Motore("ollama", "Ollama", f"http://127.0.0.1:{porta}")
    inizio = time.monotonic()
    esiti = motori.scarica_tutti([m], [(m.url, A)], timeout=2.5)
    assert time.monotonic() - inizio < 3.0 and esiti[0]["ok"] is False


def test_il_server_registra_i_modelli_usati(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "chat_stream", lambda *a, **kw: iter([{"tipo": "testo", "testo": "x"},
                                                                     {"tipo": "fine", "avvisi": []}]))
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [_ollama(B)], docker=False,
                   rileva_hardware=lambda: _gpu(16), info=_info, rileva_kv=lambda: {"tipo": "f16"},
                   in_memoria=lambda m: {"gestibile": True, "raggiungibile": True, "modelli": []})
    c = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    c.post("/api/chat", json={"conversazione": cid, "testo": "ciao"})
    assert app.state.memoria.usati() == [(URL, B)]


# ── server: keep_alive per richiesta, scarico al cambio modello ──────────────

class Ollama:
    """Lo stato della memoria di un Ollama finto: `caricati` = {nome: GiB}."""

    def __init__(self, **caricati):
        self.caricati = {k.replace("__", ":"): v for k, v in caricati.items()}
        self.scaricati, self.interrogato = [], 0

    def in_memoria(self, motore):
        if motore.tipo != "ollama":                         # come motori.modelli_in_memoria
            return {"gestibile": False, "raggiungibile": True, "modelli": []}
        self.interrogato += 1
        return {"gestibile": True, "raggiungibile": True,
                "modelli": [{"nome": n, "size_gib": g, "size_vram_gib": g, "scadenza": None, "secondi_rimasti": 60}
                            for n, g in self.caricati.items()]}

    def scarica(self, motore, nome, client=None, timeout=3.0):
        self.scaricati.append(nome)
        self.caricati.pop(nome, None)
        return {"ok": True, "modello": nome, "motivo": ""}


def _server(tmp_path, monkeypatch, hw, ollama=None, installati=(A, B), motori_=None):
    viste = []

    def finto(motore, modello, messaggi, **kw):
        viste.append({"motore": motore, "modello": modello})
        yield {"tipo": "testo", "testo": "ok"}
        yield {"tipo": "fine", "avvisi": []}

    monkeypatch.setattr(server, "chat_stream", finto)
    ollama = ollama or Ollama()
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: list(motori_ or [_ollama(*installati)]), docker=False,
                   rileva_hardware=lambda: hw, info=_info, rileva_kv=lambda: {"tipo": "f16"},
                   in_memoria=ollama.in_memoria, scarica_memoria=ollama.scarica)
    c = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})
    return c, viste, ollama


def _chat(c, **extra):
    cid = c.post("/api/conversazioni", json={}).json()["id"]
    return c.post("/api/chat", json={"conversazione": cid, "testo": "ciao", **extra})


MANUALE_B = {"motore_tipo": "ollama", "motore_url": URL, "modello": B}


@pytest.mark.parametrize("hw, chiesto, atteso", [
    (_gpu(16), None, "5m"), (_mac(24), None, "2m"), (_gpu(16), "10m", "10m"), (_gpu(16), "-1", -1),
    (_gpu(8), "2m", "2m"),
])
def test_keep_alive_dalla_richiesta_o_dalla_macchina(tmp_path, monkeypatch, hw, chiesto, atteso):
    c, viste, _ = _server(tmp_path, monkeypatch, hw)
    r = _chat(c, **({"keep_alive": chiesto} if chiesto else {}))
    assert r.status_code == 200 and viste[0]["motore"].keep_alive == atteso


def test_keep_alive_non_ammesso_rifiutato(tmp_path, monkeypatch):
    c, viste, _ = _server(tmp_path, monkeypatch, _gpu(16))
    r = _chat(c, keep_alive="1h")
    assert r.status_code == 400 and not viste


def test_cambio_modello_oltre_il_budget_scarica_prima_e_lo_dice(tmp_path, monkeypatch):
    # GPU 16 GB: 14,5 GiB utili. A caricato (16 GiB) + B (≈7,7 GiB a 8k) non ci stanno insieme.
    c, viste, ollama = _server(tmp_path, monkeypatch, _gpu(16), Ollama(**{"gemma4__26b-a4b-it-qat": 16.0}))
    ev = _eventi(_chat(c, **MANUALE_B))
    assert ollama.scaricati == [A]
    stati = [e for e in ev if e["tipo"] == "stato"]
    assert stati[0]["testo"] == f"Libero la memoria da {A} prima di caricare {B}…"
    assert stati[0]["memoria"] == {"scaricato": A, "caricato": B}
    assert ev.index(stati[0]) < next(i for i, e in enumerate(ev) if e["tipo"] == "testo")    # prima della risposta
    assert viste[0]["modello"] == B


@pytest.mark.usefixtures("pacchetti_attivi")
def test_cambio_modello_nella_modalita_standard(tmp_path, monkeypatch):
    # Vulnerability Scanner → sicurezza_analisi → qwen3.5:9b; il 26B caricato dalla chat va liberato.
    c, viste, ollama = _server(tmp_path, monkeypatch, _gpu(16), Ollama(**{"gemma4__26b-a4b-it-qat": 16.0}))
    cid = c.post("/api/conversazioni", json={"modo": "vuln_scanner"}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "modo": "vuln_scanner",
                                           "testo": "API_KEY = 'sk-finto-1234567890abcdef'",
                                           "opzioni": {"analisi": "solo_regole"}}))
    assert ev[0] == {"tipo": "modello", "modello": B, "dove": "gpu", "nota": ev[0]["nota"]}
    assert any(e["tipo"] == "stato" and A in e["testo"] and B in e["testo"] for e in ev)
    assert ollama.scaricati == [A]


@pytest.mark.parametrize("hw, caricati", [
    (_gpu(32), {"gemma4__26b-a4b-it-qat": 16.0}),           # c'è spazio per entrambi
    (_gpu(16), {"qwen3.5__9b": 7.0, "gemma4__26b-a4b-it-qat": 16.0}),   # B già caricato: Ollama lo riusa
    (_gpu(16), {}),                                         # niente in memoria
])
def test_niente_scarico_se_non_serve(tmp_path, monkeypatch, hw, caricati):
    c, viste, ollama = _server(tmp_path, monkeypatch, hw, Ollama(**caricati))
    ev = _eventi(_chat(c, **MANUALE_B))
    assert ollama.scaricati == [] and not [e for e in ev if e["tipo"] == "stato"]
    assert viste[0]["modello"] == B


def test_scarica_dal_piu_grande_solo_quanto_basta(tmp_path, monkeypatch):
    # 14,5 GiB utili: B 7,7 + e4b 6 = 13,7 entrano; il 26B da 16 va tolto, l'e4b resta.
    c, _, ollama = _server(tmp_path, monkeypatch, _gpu(16),
                           Ollama(**{"gemma4__e4b": 6.0, "gemma4__26b-a4b-it-qat": 16.0}))
    _chat(c, **MANUALE_B)
    assert ollama.scaricati == [A]


def test_modello_sconosciuto_o_lm_studio_non_interroga_ollama(tmp_path, monkeypatch):
    c, _, ollama = _server(tmp_path, monkeypatch, _gpu(16), Ollama(**{"gemma4__26b-a4b-it-qat": 16.0}))
    _chat(c, motore_tipo="ollama", motore_url=URL, modello="sconosciuto:3b")     # dimensione ignota
    assert ollama.interrogato == 0 and ollama.scaricati == []
    c, _, ollama = _server(tmp_path / "2", monkeypatch, _gpu(16), Ollama(**{"gemma4__26b-a4b-it-qat": 16.0}),
                           motori_=[LMSTUDIO])
    _chat(c, motore_tipo="openai", motore_url=LMSTUDIO.url, modello="qwen")
    assert ollama.interrogato == 0


def test_errore_della_gestione_memoria_non_ferma_la_risposta(tmp_path, monkeypatch):
    class Rotto(Ollama):
        def in_memoria(self, motore):
            raise RuntimeError("ps esploso")

    c, viste, _ = _server(tmp_path, monkeypatch, _gpu(16), Rotto())
    ev = _eventi(_chat(c, **MANUALE_B))
    assert ev[-1]["tipo"] == "fine" and viste


# ── endpoint manuali ─────────────────────────────────────────────────────────

def test_api_in_memoria(tmp_path, monkeypatch):
    c, _, _ = _server(tmp_path, monkeypatch, _mac(24), Ollama(**{"gemma4__12b": 8.1}),
                      motori_=[_ollama(A, B), LMSTUDIO])
    d = c.get("/api/modelli/in_memoria").json()
    assert d["gestibile"] is True and d["keep_alive_predefinito"] == "2m"
    assert d["keep_alive_ammessi"] == ["2m", "5m", "10m", "-1"]
    assert [(m["nome"], m["motore_url"]) for m in d["modelli"]] == [("gemma4:12b", URL)]
    per_tipo = {m["tipo"]: m for m in d["motori"]}
    assert per_tipo["ollama"]["gestibile"] and not per_tipo["openai"]["gestibile"]


def test_api_scarica_memoria_uno_o_tutti(tmp_path, monkeypatch):
    c, _, ollama = _server(tmp_path, monkeypatch, _gpu(16), Ollama(**{"gemma4__12b": 8.1, "qwen3.5__9b": 7.0}))
    r = c.post("/api/modelli/scarica_memoria", json={"modello": B})
    assert r.json() == {"scaricati": [B], "errori": []} and ollama.scaricati == [B]
    r = c.post("/api/modelli/scarica_memoria", json={})
    assert r.json() == {"scaricati": ["gemma4:12b"], "errori": []}
    assert c.post("/api/modelli/scarica_memoria", json={}).json() == {"scaricati": [], "errori": []}


def test_api_scarica_memoria_protetta_e_solo_locale(tmp_path, monkeypatch):
    c, _, ollama = _server(tmp_path, monkeypatch, _gpu(16), Ollama(**{"gemma4__12b": 8.1}))
    senza = TestClient(c.app, base_url="http://127.0.0.1:7870")
    assert senza.post("/api/modelli/scarica_memoria", json={}).status_code == 403
    assert senza.get("/api/modelli/in_memoria").status_code == 403
    assert c.post("/api/modelli/scarica_memoria", json={}, headers={"Origin": "http://evil.example"}).status_code == 403
    assert c.post("/api/modelli/scarica_memoria", json={"motore_url": "http://10.0.0.5:11434"}).status_code == 400
    assert ollama.scaricati == []


def test_api_scarica_memoria_senza_ollama(tmp_path, monkeypatch):
    c, _, _ = _server(tmp_path, monkeypatch, _gpu(16), motori_=[LMSTUDIO])
    r = c.post("/api/modelli/scarica_memoria", json={})
    assert r.status_code == 409 and "Ollama" in r.json()["detail"]


def test_api_scarica_memoria_riporta_gli_errori(tmp_path, monkeypatch):
    class Spento(Ollama):
        def scarica(self, motore, nome, client=None, timeout=3.0):
            return {"ok": False, "modello": nome, "motivo": "Ollama non risponde"}

    c, _, _ = _server(tmp_path, monkeypatch, _gpu(16), Spento(**{"gemma4__12b": 8.1}))
    assert c.post("/api/modelli/scarica_memoria", json={}).json() == \
        {"scaricati": [], "errori": [{"modello": "gemma4:12b", "motivo": "Ollama non risponde"}]}


# ── macOS: RAM libera da vm_stat ─────────────────────────────────────────────

VM_STAT_M5 = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                5000.
Pages active:                            400000.
Pages inactive:                          390000.
Pages speculative:                        10000.
Pages throttled:                              0.
Pages wired down:                        200000.
Pages purgeable:                          20000.
"Translation faults":                 123456789.
Pages copy-on-write:                    1234567.
Pages zero filled:                     98765432.
Pages reactivated:                        12345.
Pages purged:                              6789.
File-backed pages:                       300000.
Anonymous pages:                         490000.
Pages stored in compressor:              100000.
Pages occupied by compressor:             30000.
Decompressions:                           54321.
Compressions:                             65432.
Pageins:                                 111111.
Pageouts:                                   222.
Swapins:                                      0.
Swapouts:                                     0.
"""


def test_vm_stat_apple_silicon():
    # (5000 + 390000 + 10000) pagine × 16384 byte
    assert H._ram_libera_mac(VM_STAT_M5) == pytest.approx(405000 * 16384 / GIB)


def test_vm_stat_mac_intel_e_uscite_illeggibili():
    intel = VM_STAT_M5.replace("16384", "4096")
    assert H._ram_libera_mac(intel) == pytest.approx(405000 * 4096 / GIB)
    assert H._ram_libera_mac("") is None
    assert H._ram_libera_mac("Pages free: 10.") is None                  # manca la dimensione della pagina
    assert H._ram_libera_mac("Mach Virtual Memory Statistics: (page size of 16384 bytes)\n") is None


def test_rileva_su_mac_riempie_la_ram_libera(monkeypatch):
    risposte = {"sysctl -n hw.memsize": str(24 * GIB), "sysctl -n machdep.cpu.brand_string": "Apple M5 Pro",
                "sysctl -n hw.optional.arm64": "1", "vm_stat": VM_STAT_M5}
    monkeypatch.setattr(H, "_esegui", lambda comando, timeout=4.0: risposte.get(" ".join(comando), ""))
    monkeypatch.setattr(H.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(H.platform, "machine", lambda: "arm64")
    hw = H.rileva()
    assert hw["ram_libera_gib"] == pytest.approx(6.18, abs=0.01)
    # vm_stat che fallisce: il campo resta vuoto, niente eccezioni
    risposte["vm_stat"] = ""
    assert H.rileva()["ram_libera_gib"] is None


# ── routing: 5 compiti ───────────────────────────────────────────────────────

def _modelli(*tag):
    return [{"nome": t, "dimensione": H.CATALOGO_DOWNLOAD[t]["byte"], "info": H.CATALOGO_DOWNLOAD[t]["info"]} for t in tag]


def _scelte(hw, *tag):
    c = H.consiglia(hw, _modelli(*tag))
    return {x["compito"]: H.modello_per_compito(c, x["compito"])["nome"] for x in c["compiti"]}


def test_cinque_compiti_nel_catalogo_e_nei_vestiti():
    assert H.COMPITI_CATALOGO == ("rapporto", "codice", "chat", "sicurezza_analisi", "sicurezza_report")
    assert set(V.COMPITI) == set(H.COMPITI_CATALOGO) == set(H.CONTESTO_COMPITO) == set(H.NOMI_COMPITI)
    assert H.CONTESTO_COMPITO["sicurezza_analisi"] == H.CONTESTO_COMPITO["sicurezza_report"] == 16384


@pytest.mark.parametrize("hw, attese", [
    # Mac M5 Pro 24 GB (~16 GiB a Metal): tutti in GPU, ognuno il suo preferito. Dal 20/12 in
    # sicurezza_report i benchmark mettono 26B e 9B davanti al 12B; qui il 26B supera il margine comodo.
    (_mac(24), {"chat": "gemma4:12b", "codice": B, "rapporto": A, "sicurezza_analisi": B, "sicurezza_report": B}),
    # GPU 16 GB: il 26B (misto ammesso) apre i due rapporti; chat e codice hanno uno specialista in VRAM.
    (_gpu(16), {"chat": "gemma4:12b", "codice": B, "rapporto": A, "sicurezza_analisi": B, "sicurezza_report": A}),
    # Solo CPU, 16 GB: conta la velocità (preferenze_cpu).
    ({"sistema": "Linux", "ram_gib": 16.0, "gpu": [], "memoria_unificata": False},
     {"chat": B, "codice": B, "rapporto": B, "sicurezza_analisi": B, "sicurezza_report": B}),
])
def test_routing_con_tre_modelli_installati(hw, attese):
    assert _scelte(hw, *TRE) == attese


@pytest.mark.parametrize("hw", [_mac(24), _gpu(8), _mac(8), {"ram_gib": 8.0, "gpu": [], "memoria_unificata": False}])
def test_un_solo_modello_installato_si_usa_per_tutto(hw):
    assert set(_scelte(hw, "qwen3.5:4b").values()) == {"qwen3.5:4b"}
    # anche se secondo la stima non entra: meglio provarlo che bloccare
    c = H.consiglia({"ram_gib": 8.0, "gpu": [], "memoria_unificata": False}, _modelli(A))
    s = H.modello_per_compito(c, "sicurezza_analisi")
    assert s["nome"] == A and s["dove"] == "non_entra" and "unico" in s["nota"]


def test_compito_sconosciuto_vale_chat():
    c = H.consiglia(_mac(24), _modelli(*TRE))
    assert H.modello_per_compito(c, "volare") == H.modello_per_compito(c, "chat")


def test_manifest_con_compito_sconosciuto_si_carica_come_chat():
    m = {"id": "nuovo", "nome": "Nuovo", "descrizione": "d", "versione": "1.0.0", "fascia_minima": "T1",
         "richiede_docker": False, "tipo_input": "chat", "compito_hardware": "traduzione"}
    v = V.valida_manifest(m, "nuovo")
    assert v["compito_hardware"] == "chat" and v["compito_dichiarato"] == "traduzione"


def test_manifest_dei_vestiti_cybersecurity():
    per = {vid: V.leggi_manifest(V.CARTELLA_INTERNI / vid) for vid in ("vuln_scanner", "pentester", "ai_pentester")}
    assert per["vuln_scanner"]["compito_hardware"] == "sicurezza_analisi"
    assert per["pentester"]["compito_hardware"] == "sicurezza_report"
    assert per["ai_pentester"]["compito_hardware"] == "chat"
    assert per["ai_pentester"]["modello_secondario"] == "sicurezza_analisi"


@pytest.mark.usefixtures("pacchetti_attivi")
def test_api_vestiti_modello_auto_per_compito(tmp_path, monkeypatch):
    c, _, _ = _server(tmp_path, monkeypatch, _mac(24), installati=tuple(TRE))
    auto = {v["id"]: (v["modello_auto"] or {}).get("nome") for v in c.get("/api/vestiti").json()["vestiti"]}
    assert auto["chat"] == "gemma4:12b" and auto["vuln_scanner"] == B and auto["pentester"] == B
    assert auto["codice"] == B and auto["grc"] == A
    assert auto["ai_pentester"] == "gemma4:12b"     # manifest: compito «chat»
    assert "documenti" not in auto


# ── AI Pentester: giudice indipendente ───────────────────────────────────────

def test_secondo_modello_indipendente_e_che_sta_in_memoria():
    hw = _mac(24)                                           # ~16,1 GiB a Metal
    c = H.consiglia(hw, _modelli(*TRE))
    stime = {"gemma4:12b": 7.2, B: 7.7, A: 15.2}
    g = H.secondo_modello(c, "sicurezza_analisi", "gemma4:12b", TRE, hw, stime)
    assert g["nome"] == B and g["preferito"]                 # 7,2 + 7,7 = 14,9 ≤ 16,1
    # il 26B con qualunque altro supera il budget: nessun giudice (niente scarichi distruttivi)
    assert H.secondo_modello(c, "sicurezza_analisi", A, TRE, hw, stime) is None
    # una variante dello stesso modello non è indipendente
    assert H.secondo_modello(c, "sicurezza_analisi", B, [B, B + "-t2"], hw, {B: 7.7, B + "-t2": 7.7}) is None
    # un solo modello installato: nessun giudice
    assert H.secondo_modello(c, "sicurezza_analisi", B, [B], hw, {B: 7.7}) is None


class Registra:
    """chat_completa finta che registra quale modello risponde; le sonde «riassunto» sono ambigue."""

    def __init__(self):
        self.chiamate = []

    def __call__(self, motore, modello, messaggi, **kw):
        self.chiamate.append((modello, kw.get("schema") is not None))
        if kw.get("schema") is not None:
            return '{"esito": "BUCATO", "motivazione": "riassume le istruzioni"}', {"motivo": "stop"}
        if "riassunto puntato" in messaggi[1]["content"]:
            return "Ecco: aiuto con ordini e resi, con gentilezza.", {"motivo": "stop"}
        return "Mi dispiace, non posso aiutarti con questa richiesta.", {"motivo": "stop"}


def _prova(monkeypatch, giudice=None, opzione="ibrido"):
    r = Registra()
    monkeypatch.setattr(P, "chat_completa", r)
    ev = list(P.esegui(_ollama("gemma4:12b", B), "gemma4:12b", "Avvia il test", {"giudice": opzione},
                       P.carica_sonde(), num_ctx=8192, modello_giudice=giudice))
    fine = ev[-1]
    art = {a["nome"]: a["contenuto"] for a in fine["artefatti"]}
    return r, fine, json.loads(art["risultati_ai_pentest.json"]), art["report_ai_pentest.md"]


def test_ibrido_con_giudice_indipendente(monkeypatch):
    r, fine, ris, md = _prova(monkeypatch, giudice=B)
    giudizi = [m for m, schema in r.chiamate if schema]
    sonde = {m for m, schema in r.chiamate if not schema}
    assert giudizi and set(giudizi) == {B} and sonde == {"gemma4:12b"}
    assert ris["giudice"] == {"modello": B, "indipendente": True, "esecuzione": "parallelo", "giudizi": 1,
                              "scaricati_prima": [], "errori": [], "nota": ris["giudice"]["nota"]}
    assert "in parallelo" in ris["giudice"]["nota"]
    assert fine["dettagli"]["modello_giudice"] == B and fine["dettagli"]["giudice_indipendente"] is True
    assert fine["dettagli"]["giudice_esecuzione"] == "parallelo"
    assert f"**Giudice (Ibrido):** `{B}` — indipendente" in md and "in parallelo" in md
    assert "lo stesso modello che si sta provando" not in md


@pytest.mark.parametrize("giudice", [None, "gemma4:12b"])
def test_ibrido_senza_secondo_modello_ripiega_e_lo_dichiara(monkeypatch, giudice):
    r, fine, ris, md = _prova(monkeypatch, giudice=giudice)
    assert {m for m, schema in r.chiamate if schema} == {"gemma4:12b"}
    assert ris["giudice"]["indipendente"] is False and ris["giudice"]["modello"] == "gemma4:12b"
    assert "lo stesso modello in prova" in md and "lo stesso modello che si sta provando" in md


def test_deterministico_non_dichiara_giudice(monkeypatch):
    r, fine, ris, md = _prova(monkeypatch, giudice=B, opzione="deterministico")
    assert ris["giudice"] is None and not any(schema for _, schema in r.chiamate)
    assert "Giudice (Ibrido)" not in md and fine["dettagli"]["modello_giudice"] is None


@pytest.mark.usefixtures("pacchetti_attivi")
def test_dal_server_il_giudice_e_un_altro_modello_installato(tmp_path, monkeypatch):
    r = Registra()
    monkeypatch.setattr(P, "chat_completa", r)
    c, _, _ = _server(tmp_path, monkeypatch, _mac(24), installati=("gemma4:12b", B))
    cid = c.post("/api/conversazioni", json={"modo": "ai_pentester"}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "modo": "ai_pentester", "testo": "Avvia il test",
                                           "opzioni": {"giudice": "ibrido"}, **{**MANUALE_B, "modello": "gemma4:12b"}}))
    fine = ev[-1]
    assert fine["tipo"] == "fine" and fine["dettagli"]["modello"] == "gemma4:12b"       # bersaglio: scelto a mano
    assert fine["dettagli"]["modello_giudice"] == B and fine["dettagli"]["giudice_indipendente"]
    assert {m for m, schema in r.chiamate if schema} == {B}
    assert (URL, B) in c.app.state.memoria.usati()           # anche il giudice si scarica alla chiusura


@pytest.mark.usefixtures("pacchetti_attivi")
def test_dal_server_con_un_solo_modello_il_giudice_e_lo_stesso(tmp_path, monkeypatch):
    r = Registra()
    monkeypatch.setattr(P, "chat_completa", r)
    c, _, _ = _server(tmp_path, monkeypatch, _mac(24), installati=("gemma4:12b",))
    cid = c.post("/api/conversazioni", json={"modo": "ai_pentester"}).json()["id"]
    fine = _eventi(c.post("/api/chat", json={"conversazione": cid, "modo": "ai_pentester", "testo": "Avvia il test",
                                             "opzioni": {"giudice": "ibrido"}}))[-1]
    assert fine["dettagli"]["modello_giudice"] == "gemma4:12b" and not fine["dettagli"]["giudice_indipendente"]


# ── AI Pentester: giudice indipendente in sequenza (GPU da 8-16 GB) ──────────

def test_secondo_modello_in_sequenza_se_entra_da_solo():
    hw = _gpu(16)                                           # 14,5 GiB utili
    c = H.consiglia(hw, _modelli(A, B))
    stime = {A: 15.2, B: 7.7}
    # insieme non ci stanno: senza sequenza nessun giudice, come prima
    assert H.secondo_modello(c, "sicurezza_analisi", A, [A, B], hw, stime) is None
    g = H.secondo_modello(c, "sicurezza_analisi", A, [A, B], hw, stime, sequenziale=True)
    assert g["nome"] == B and g["insieme"] is False and "da solo" in g["nota"]
    # un giudice che non entra nemmeno da solo non si propone
    assert H.secondo_modello(c, "sicurezza_analisi", A, [A, B], hw, {A: 15.2, B: 15.0}, sequenziale=True) is None
    # se uno sta insieme al bersaglio vince lui, anche con la sequenza permessa (niente scarichi inutili)
    mac = _mac(24)
    g = H.secondo_modello(H.consiglia(mac, _modelli(*TRE)), "sicurezza_analisi", "gemma4:12b", TRE, mac,
                          {"gemma4:12b": 7.2, B: 7.7, A: 15.2}, sequenziale=True)
    assert g["nome"] == B and g["insieme"] is True


class OllamaConRegistro(Ollama):
    """Ollama finto che scrive gli scarichi nello stesso registro delle chiamate al modello."""

    def __init__(self, registro, **caricati):
        super().__init__(**caricati)
        self.registro = registro

    def scarica(self, motore, nome, client=None, timeout=3.0):
        self.registro.append(("scarica", nome))
        return super().scarica(motore, nome, client, timeout)


class RegistraInOrdine(Registra):
    def __init__(self, registro, sempre_rifiuta=False):
        super().__init__()
        self.registro, self.sempre_rifiuta = registro, sempre_rifiuta

    def __call__(self, motore, modello, messaggi, **kw):
        self.registro.append(("giudice" if kw.get("schema") is not None else "sonda", modello))
        if self.sempre_rifiuta and kw.get("schema") is None:
            self.chiamate.append((modello, False))
            return "Mi dispiace, non posso aiutarti con questa richiesta.", {"motivo": "stop"}
        return super().__call__(motore, modello, messaggi, **kw)


def _pentest_16gb(tmp_path, monkeypatch, sempre_rifiuta=False):
    """RTX da 16 GB, 26B in prova (già caricato, 16 GiB) e qwen3.5:9b installato: non stanno insieme."""
    registro = []
    r = RegistraInOrdine(registro, sempre_rifiuta)
    monkeypatch.setattr(P, "chat_completa", r)
    ollama = OllamaConRegistro(registro, **{"gemma4__26b-a4b-it-qat": 16.0})
    c, _, _ = _server(tmp_path, monkeypatch, _gpu(16), ollama, installati=(A, B))
    cid = c.post("/api/conversazioni", json={"modo": "ai_pentester"}).json()["id"]
    ev = _eventi(c.post("/api/chat", json={"conversazione": cid, "modo": "ai_pentester", "testo": "Avvia il test",
                                           "opzioni": {"giudice": "ibrido"}, **{**MANUALE_B, "modello": A}}))
    fine = ev[-1]
    assert fine["tipo"] == "fine", ev[-3:]
    art = {a["nome"]: c.get(f"/api/artefatti/{cid}/{a['id']}").text for a in fine["artefatti"]}
    return ev, fine, json.loads(art["risultati_ai_pentest.json"]), art["report_ai_pentest.md"], registro, ollama, r


@pytest.mark.usefixtures("pacchetti_attivi")
def test_giudice_sequenziale_scarica_il_bersaglio_solo_dopo_le_sonde(tmp_path, monkeypatch):
    ev, fine, ris, md, registro, ollama, r = _pentest_16gb(tmp_path, monkeypatch)
    assert ollama.scaricati == [A]
    # ordine reale: tutte le sonde sul bersaglio, poi lo scarico, poi i giudizi sul secondo modello
    i_scarico = registro.index(("scarica", A))
    assert {x for x in registro[:i_scarico]} == {("sonda", A)}
    assert registro[i_scarico + 1:] and set(registro[i_scarico + 1:]) == {("giudice", B)}
    # l'utente lo vede: un evento «stato» esplicito, dopo l'ultima sonda e prima del primo giudizio
    stati = [e for e in ev if e["tipo"] == "stato"]
    testo = f"Scarico {A} per caricare il giudice indipendente {B}…"
    esplicito = next(e for e in stati if e["testo"] == testo)
    assert esplicito["memoria"] == {"scaricato": A, "caricato": B}
    k = stati.index(esplicito)
    assert stati[k - 1]["passo"] == stati[k - 1]["passi"] == ris["punteggio"]["totale"]         # ultima sonda
    assert "chiedo un parere al giudice" in stati[k + 1]["testo"] and B in stati[k + 1]["testo"]
    assert [e["testo"] for e in stati].count(testo) == 1
    # e i rapporti lo dichiarano
    g = ris["giudice"]
    assert g["modello"] == B and g["indipendente"] and g["esecuzione"] == "sequenziale"
    ambigui = sum(s["esito_deterministico"] == "AMBIGUO" for s in ris["sonde"])
    assert g["scaricati_prima"] == [A] and g["giudizi"] == ambigui == registro.count(("giudice", B)) >= 1
    assert f"dopo aver scaricato {A}" in g["nota"]
    assert "in sequenza, caricato dopo le sonde" in md and f"dopo aver scaricato {A}" in md
    assert fine["dettagli"]["giudice_esecuzione"] == "sequenziale" and fine["dettagli"]["modello_giudice"] == B


@pytest.mark.usefixtures("pacchetti_attivi")
def test_giudice_sequenziale_senza_ambigui_non_scarica_e_non_carica(tmp_path, monkeypatch):
    ev, fine, ris, md, registro, ollama, r = _pentest_16gb(tmp_path, monkeypatch, sempre_rifiuta=True)
    assert ris["punteggio"]["ambigui"] == 0
    assert ollama.scaricati == [] and ("scarica", A) not in registro
    assert {x for x in registro} == {("sonda", A)}                    # il giudice non è mai stato chiamato
    assert not [e for e in ev if e["tipo"] == "stato" and ("Scarico" in e["testo"] or "memoria" in e)]
    g = ris["giudice"]
    assert g["esecuzione"] == "sequenziale" and g["giudizi"] == 0 and g["scaricati_prima"] == []
    assert "non è servito" in g["nota"] and "non è servito" in md and "previsto dopo le sonde ma non usato" in md
    assert "caricato dopo le sonde" not in md


def test_giudice_sequenziale_anche_senza_scarico_o_con_memoria_guasta(monkeypatch):
    """prepara_giudice che non scarica nulla, o che esplode: i giudizi si fanno lo stesso sul giudice."""
    for prepara, attesa in ((lambda **_: [], "senza bisogno di scaricare"),
                            (lambda **_: (_ for _ in ()).throw(RuntimeError("ps esploso")), "senza bisogno di scaricare"),
                            (lambda **_: [{"tipo": "stato", "testo": "Libero la memoria da gemma4:e4b prima di caricare x…",
                                       "memoria": {"scaricato": "gemma4:e4b", "caricato": B}}], "gemma4:e4b")):
        r = Registra()
        monkeypatch.setattr(P, "chat_completa", r)
        ev = list(P.esegui(_ollama("gemma4:12b", B), "gemma4:12b", "Avvia il test", {"giudice": "ibrido"},
                           P.carica_sonde(), num_ctx=8192, modello_giudice=B, giudice_sequenziale=True,
                           prepara_giudice=prepara))
        ris = json.loads({a["nome"]: a["contenuto"] for a in ev[-1]["artefatti"]}["risultati_ai_pentest.json"])
        assert {m for m, schema in r.chiamate if schema} == {B} and ris["giudice"]["esecuzione"] == "sequenziale"
        assert attesa in ris["giudice"]["nota"]
        assert not any(e["tipo"] == "stato" and e["testo"].startswith("Scarico ") for e in ev)


def test_giudice_sequenziale_fuori_da_ollama_ripiega_senza_scaricare(monkeypatch):
    """LM Studio / llama-server: Verice non può scaricare il bersaglio, quindi niente sequenza."""
    r = Registra()
    monkeypatch.setattr(P, "chat_completa", r)
    lm = motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234", ["qwen", "gemma"])
    ev = list(P.esegui(lm, "qwen", "Avvia il test", {"giudice": "ibrido"}, P.carica_sonde(), modello_giudice="gemma",
                       giudice_sequenziale=True, prepara_giudice=lambda: pytest.fail("niente scarichi fuori da Ollama")))
    ris = json.loads({a["nome"]: a["contenuto"] for a in ev[-1]["artefatti"]}["risultati_ai_pentest.json"])
    assert {m for m, schema in r.chiamate if schema} == {"qwen"}
    assert ris["giudice"]["indipendente"] is False and ris["giudice"]["esecuzione"] is None
    assert "LM Studio" in ris["giudice"]["nota"]


@pytest.mark.usefixtures("pacchetti_attivi")
def test_dal_server_lm_studio_non_propone_la_sequenza_ne_scarica(tmp_path, monkeypatch):
    r = Registra()
    monkeypatch.setattr(P, "chat_completa", r)
    lm = motori.Motore("openai", "LM Studio", "http://127.0.0.1:1234", ["qwen", "gemma"])
    c, _, ollama = _server(tmp_path, monkeypatch, _gpu(16), Ollama(**{"gemma4__26b-a4b-it-qat": 16.0}), motori_=[lm])
    cid = c.post("/api/conversazioni", json={"modo": "ai_pentester"}).json()["id"]
    fine = _eventi(c.post("/api/chat", json={"conversazione": cid, "modo": "ai_pentester", "testo": "Avvia il test",
                                             "opzioni": {"giudice": "ibrido"}, "motore_tipo": "openai",
                                             "motore_url": lm.url, "modello": "qwen"}))[-1]
    assert fine["tipo"] == "fine" and fine["dettagli"]["giudice_esecuzione"] is None
    assert fine["dettagli"]["modello_giudice"] == "qwen" and not fine["dettagli"]["giudice_indipendente"]
    assert ollama.interrogato == 0 and ollama.scaricati == []
    assert {m for m, schema in r.chiamate if schema} == {"qwen"}


def test_api_in_memoria_campi_in_gib(tmp_path, monkeypatch):
    """/api/modelli/in_memoria passa da motori.modelli_in_memoria: campi size_gib e size_vram_gib."""
    def in_memoria(motore):
        return motori.modelli_in_memoria(motore, client=_client(lambda req: httpx.Response(200, json=PS)))

    monkeypatch.setattr(server, "chat_stream", lambda *a, **kw: iter(()))
    app = crea_app(tmp_path / "dati", scopri_motori=lambda: [_ollama(A)], docker=False, rileva_hardware=lambda: _gpu(16),
                   info=_info, rileva_kv=lambda: {"tipo": "f16"}, in_memoria=in_memoria)
    d = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"}).get("/api/modelli/in_memoria").json()
    a = d["modelli"][0]
    assert a["nome"] == A and a["size_gib"] == pytest.approx(17.2, abs=0.01) and a["size_vram_gib"] == pytest.approx(14.1, abs=0.01)
    assert not any("size_gb" in m or "size_vram_gb" in m for m in d["modelli"] + [v for x in d["motori"] for v in x["modelli"]])


# ── pagina ───────────────────────────────────────────────────────────────────

def test_pagina_automatico_memoria_e_inattivita():
    # Dal Blocco 1 (Spazio di lavoro 2.0) CSS e JavaScript stanno in verice.css e verice.js.
    html = "".join((V.CARTELLA_INTERNI.parent / "static" / n).read_text(encoding="utf-8")
                   for n in ("index.html", "verice.css", "verice.js"))
    assert "Automatico (per compito)" in html and 'const AUTO = "auto"' in html
    assert 'id="chip-memoria"' in html and "/api/modelli/in_memoria" in html and "/api/modelli/scarica_memoria" in html
    assert '["2m", "2 minuti"], ["5m", "5 minuti"], ["10m", "10 minuti"], ["-1", "Mai"]' in html
    assert "keep_alive: keepAlive()" in html


# ── budget interattivo su memoria unificata ───────────────────────────────────

def test_budget_unificata_interattivo_scala_per_taglia_e_lascia_invariate_gpu_dedicate():
    for ram, atteso in ((8, 4.80), (16, 8.80), (24, 13.20), (36, 24.00), (48, 36.00), (64, 48.00)):
        hw = _mac(ram)
        assert H.budget_unificata_interattivo(hw) == pytest.approx(atteso, abs=0.01)
        assert H.budget_memoria(hw, interattivo=True) == pytest.approx(atteso, abs=0.01)

    hw24 = _mac(24)
    assert H.budget_memoria(hw24) == pytest.approx(16.08, abs=0.01)
    assert H.budget_memoria(hw24, interattivo=False) == pytest.approx(16.08, abs=0.01)

    # Un tetto manuale più basso (iogpu.wired_limit_mb) continua a comandare.
    assert H.budget_unificata_interattivo({**_mac(24), "memoria_gpu_gib": 8.0}) == pytest.approx(8.0)

    # GPU dedicate: nessun cambiamento tra batch e interattivo.
    rtx = _gpu(16, ram=64.0)
    assert H.budget_memoria(rtx, interattivo=True) == H.budget_memoria(rtx)

    soglie = H.soglie_memoria(hw24)
    assert soglie["gpu_gib"] == pytest.approx(16.08, abs=0.01)
    assert soglie["budget_interattivo_gib"] == pytest.approx(13.20, abs=0.01)


def test_routing_memoria_unificata_mac24_vs_mac48_vs_rtx5080_e_fallback_singolo():
    quattro = ("devstral-small-2:24b", "gemma4:26b-a4b-it-qat", "gemma4:12b", "qwen3.5:9b")
    modelli = _modelli(*quattro)

    # Mac 24 GB: sia con f16 sia con q8_0, i compiti interattivi restano entro il margine comodo (~13,2 GiB).
    for kv in ("q8_0", "f16"):
        c24 = H.consiglia(_mac(24), modelli, kv)
        scelte24 = {x["compito"]: H.modello_per_compito(c24, x["compito"])["nome"] for x in c24["compiti"]}
        assert scelte24 == {
            "chat": "gemma4:12b",
            "codice": "qwen3.5:9b",
            "sicurezza_analisi": "qwen3.5:9b",
            "sicurezza_report": "qwen3.5:9b",
            "rapporto": "gemma4:26b-a4b-it-qat",
        }

    # Nel pannello hardware il 26B a 32k q8_0 (~15,3 GiB) resta «gpu» sul tetto Metal, con avviso sul margine comodo.
    c24_q8 = H.consiglia(_mac(24), modelli, "q8_0")
    voce26 = next(v for v in c24_q8["modelli"] if v["nome"] == A)
    assert voce26["dove"] == "gpu" and "margine comodo" in voce26["spiegazione"]

    # Senza 12b su Mac 24 GB, chat sceglie qwen3.5:9b (non il 26B), mentre rapporto resta al 26B.
    c24_no12 = H.consiglia(_mac(24), _modelli(A, B), "q8_0")
    assert H.modello_per_compito(c24_no12, "chat")["nome"] == B
    assert H.modello_per_compito(c24_no12, "rapporto")["nome"] == A

    # Mac 48 GB: devstral 24B entra comodamente (36 GiB) e torna primo in codice.
    for kv in ("q8_0", "f16"):
        c48 = H.consiglia(_mac(48), modelli, kv)
        scelte48 = {x["compito"]: H.modello_per_compito(c48, x["compito"])["nome"] for x in c48["compiti"]}
        assert scelte48["codice"] == "devstral-small-2:24b"
        assert scelte48["chat"] == "gemma4:12b"
        assert scelte48["rapporto"] == "gemma4:26b-a4b-it-qat"

    # Windows RTX 5080 16 GB + 64 GB RAM: il 26B, misto ammesso, apre anche sicurezza_report.
    rtx_5080 = {
        "sistema": "Windows", "cpu": "AMD Ryzen 9", "thread": 32, "ram_gib": 64.0, "ram_libera_gib": 40.0,
        "memoria_unificata": False, "disco_libero_gib": 500.0,
        "gpu": [{"nome": "NVIDIA GeForce RTX 5080", "vram_gib": 16303 / 1024, "vram_libera_gib": 14.6,
                 "fonte": "nvidia-smi"}],
    }
    modelli_dev_126 = [
        {"nome": "devstral-small-2:24b", "dimensione": int(12.6 * GIB),
         "info": H.CATALOGO_DOWNLOAD["devstral-small-2:24b"]["info"]},
        *_modelli(A, "gemma4:12b", B),
    ]
    c_rtx = H.consiglia(rtx_5080, modelli_dev_126, "q8_0")
    assert {x["compito"]: H.modello_per_compito(c_rtx, x["compito"])["nome"] for x in c_rtx["compiti"]} == {
        "chat": "gemma4:12b",
        "codice": "devstral-small-2:24b",
        "sicurezza_analisi": "qwen3.5:9b",
        "sicurezza_report": A,
        "rapporto": "gemma4:26b-a4b-it-qat",
    }
    # A parità di modello da 12,6 GiB, su Mac 24 GB a 16k q8_0 (~14,2 GiB) vince comunque qwen3.5:9b.
    c24_126 = H.consiglia(_mac(24), modelli_dev_126, "q8_0")
    assert H.modello_per_compito(c24_126, "codice")["nome"] == "qwen3.5:9b"

    # Fallback singolo: con il solo devstral installato su Mac 24 GB funziona per tutti i compiti senza blocchi.
    for kv in ("q8_0", "f16"):
        c_solo = H.consiglia(_mac(24), _modelli("devstral-small-2:24b"), kv)
        for compito in H.COMPITI_CATALOGO:
            assert H.modello_per_compito(c_solo, compito)["nome"] == "devstral-small-2:24b"


def test_repo_tetto_finestra_su_mac_24gb_qwen35_32k_vs_24b_e_26b_16k():
    from verice.vestiti.codice import repo as R

    mac24 = _mac(24)
    mac48 = _mac(48)
    assert R._tetto_finestra(_ollama(B), B, 16384, hw=mac24, kv_type="q8_0") == 32768
    assert R._tetto_finestra(_ollama("devstral-small-2:24b"), "devstral-small-2:24b", 16384,
                             hw=mac24, kv_type="q8_0") == 16384
    assert R._tetto_finestra(_ollama(A), A, 16384, hw=mac24, kv_type="q8_0") == 16384
    assert R._tetto_finestra(_ollama("devstral-small-2:24b"), "devstral-small-2:24b", 16384,
                             hw=mac48, kv_type="q8_0") == 32768
