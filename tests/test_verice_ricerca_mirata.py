"""Ricerca nei documenti lunghi: domanda in un'altra lingua, confronto fra documenti, passaggi non letti."""
import json
import sys
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RADICE / "src"))

from fastapi.testclient import TestClient  # noqa: E402

from verice import epistemic as EP  # noqa: E402
from verice import indice_progetto as IP  # noqa: E402
from verice import ricerca_mirata as RM  # noqa: E402
from verice import server  # noqa: E402
from verice.motori import Motore  # noqa: E402
from verice.progetti import NOTA_PARZIALI, Progetti, budget_documenti_interi  # noqa: E402

LIMITE = "Each pump module shall have a cyclomatic complexity of 15 or lower."
SCONSIGLIA = "This handbook does not recommend agile methods for the critical parts."


E4B = Motore("ollama", "Ollama", "http://127.0.0.1:1", ["gemma4:e4b"])


def _hw():
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 32.0, "ram_libera_gib": 16.0,
            "gpu": [{"nome": "NVIDIA GeForce RTX", "vram_gib": 8.0, "vram_libera_gib": 8.0, "fonte": "nvidia-smi"}],
            "memoria_unificata": False, "disco_libero_gib": 100.0}


def _riempi(tema: str, n: int = 330) -> str:
    return "".join(f"## Section {i}\nThe {tema} of the project is described here for the users of part {i}.\n\n"
                   for i in range(n))


REGOLE = "# Rules 7150.2\n" + _riempi("process and the review") + f"## Limits\n{LIMITE}\n\n" + _riempi("training")
GUIDA = "# Handbook\n" + _riempi("safety analysis") + f"## Process\n{SCONSIGLIA}\n\n" + _riempi("testing")
DOCUMENTI = [{"nome": "Rules-7150.2.md", "testo_intero": REGOLE}, {"nome": "Handbook.md", "testo_intero": GUIDA}]


def _indice(tmp_path):
    cartella = tmp_path / "doc"
    cartella.mkdir()
    for d in DOCUMENTI:
        (cartella / d["nome"]).write_text(d["testo_intero"], encoding="utf-8")
    return IP.aggiorna_indice({"id": "x", "nome": "P", "file": [], "cartella_locale": str(cartella)}, tmp_path / "dati")


def _risposta(*ricerche):
    return json.dumps({"searches": [{"document": n, "words": p} for n, p in ricerche]})


# ---------- Quando serve il piano ----------

@pytest.mark.parametrize("domanda, serve", [
    ("Qual è il limite di complessità per le pompe?", True),                       # altra lingua
    ("Compare the two documents on agile methods.", True),
    ("Do the rules and the handbook say the same thing about testing?", True),
    ("What do Handbook and Rules 7150.2 say about testing?", True),                # due documenti nominati
    ("What is the complexity limit in the rules?", False),
    ("Is a module with a differently written interface allowed?", False),
    ("", False),
])
def test_il_modello_si_chiama_solo_quando_serve(domanda, serve):
    assert RM.serve_piano(domanda, DOCUMENTI) is serve


def test_un_solo_documento_nella_stessa_lingua_non_chiama_il_modello():
    assert not RM.serve_piano("Compare the two methods in the handbook.", DOCUMENTI[1:])


def test_documenti_nominati_con_nome_o_sigla():
    assert RM.documenti_nominati("What does NPR 7150.2 require?", DOCUMENTI) == ["Rules-7150.2.md"]
    assert RM.documenti_nominati("What does the handbook say?", DOCUMENTI) == ["Handbook.md"]


# ---------- Risposta del modello ----------

def test_piano_valido_e_voci_da_scartare():
    testo = "Ecco: " + _risposta((1, "cyclomatic  complexity"), (0, "agile"), (3, "fuori elenco"), (2, "  "),
                                 (1, "cyclomatic complexity"))
    assert RM.leggi_piano(testo, DOCUMENTI) == [("Rules-7150.2.md", "cyclomatic complexity"), (None, "agile")]
    assert len(RM.leggi_piano(_risposta(*[(0, f"parola{i}") for i in range(9)]), DOCUMENTI)) == RM.MAX_RICERCHE
    assert len(RM.leggi_piano(_risposta((0, "x" * 5000)), DOCUMENTI)[0][1]) == RM.MAX_PAROLE


@pytest.mark.parametrize("testo", ["", "non lo so", "{", "[]", '{"searches": 3}', '{"searches": [1, {"document": true, "words": "a"}]}',
                                   '{"searches": [{"document": "1", "words": "a"}, {"document": 1, "words": 4}]}'])
def test_risposta_illeggibile_da_un_piano_vuoto(testo):
    assert RM.leggi_piano(testo, DOCUMENTI) == []


def test_se_il_modello_non_risponde_il_piano_e_vuoto():
    def rotto(messaggi):
        raise RuntimeError("motore spento")
    assert RM.crea_piano("Qual è il limite per le pompe?", DOCUMENTI, rotto) == []


def test_i_messaggi_elencano_i_documenti_con_la_lingua():
    utente = RM.messaggi_piano("Qual è il limite?", DOCUMENTI)[-1]["content"]
    assert "1. Rules-7150.2.md (English): # Rules 7150.2" in utente and "2. Handbook.md (English)" in utente
    assert utente.endswith("Question:\nQual è il limite?")


def test_le_ricerche_si_alternano_e_la_domanda_pesa_la_meta():
    assert RM.alterna([["a", "b", "c"], ["d", "a"]], ["x", "y", "b"]) == ["a", "d", "x", "b", "c", "y"]
    assert RM.alterna([[]], ["x", "y"]) == ["x", "y"] and RM.alterna([], []) == []


# ---------- Selezione dei passaggi ----------

def test_domanda_in_italiano_trova_il_passaggio_inglese(tmp_path):
    ind, domanda = _indice(tmp_path), "Qual è il limite di complessità ciclomatica per le pompe?"
    assert LIMITE not in IP.seleziona_contesto(ind, "P", domanda, 6000)["testo"]        # il difetto di prima
    r = IP.seleziona_contesto(ind, "P", domanda, 6000,
                              pianifica=lambda d, docs: [("Rules-7150.2.md", "cyclomatic complexity limit")])
    assert LIMITE in r["testo"] and len(r["testo"]) <= 6000


def test_nel_confronto_ogni_documento_ha_il_suo_posto(tmp_path):
    ind = _indice(tmp_path)
    piano = [("Rules-7150.2.md", "process review training part"), ("Handbook.md", "recommend agile methods")]
    r = IP.seleziona_contesto(ind, "P", "Compare the process and the review of the rules with the handbook", 5000,
                              pianifica=lambda d, docs: piano)
    assert SCONSIGLIA in r["testo"] and "process and the review" in r["testo"] and len(r["testo"]) <= 5000
    assert r["piano"] == piano


def test_il_piano_si_aggiunge_alle_parole_della_domanda(tmp_path):
    ind = _indice(tmp_path)
    r = IP.seleziona_contesto(ind, "P", "cyclomatic complexity", 6000, pianifica=lambda d, docs: [("Handbook.md", "agile")])
    assert LIMITE in r["testo"] and SCONSIGLIA in r["testo"]


def test_una_parola_comune_con_il_trattino_non_copre_quella_cercata():
    nodi = [{"id": str(i), "file": "note.md", "sezione": "", "testo": x} for i, x in enumerate(
        ["The safety-critical software of the project. " * 3, "Agile is not recommended for safety-critical parts.",
         "The safety-critical review."])]
    punti = IP._punteggi_bm25(nodi, "agile safety-critical", trattino_e_sigla=False)
    assert max(punti) == punti[1] and punti[1] > 1.5 * punti[2]
    assert IP._punteggi_bm25(nodi, "safety-critical")[2] > 6          # nella domanda dell'utente resta una sigla


@pytest.mark.parametrize("piano", [[], [("Handbook.md", "zzzz")]])
def test_piano_vuoto_o_inutile_lascia_la_selezione_di_prima(tmp_path, piano):
    ind, domanda = _indice(tmp_path), "What is the cyclomatic complexity limit?"
    prima = IP.seleziona_contesto(ind, "P", domanda, 6000)
    dopo = IP.seleziona_contesto(ind, "P", domanda, 6000, pianifica=lambda d, docs: piano)
    assert dopo["testo"] == prima["testo"]


def test_se_il_progetto_entra_intero_non_si_pianifica(tmp_path):
    def mai(domanda, documenti):
        raise AssertionError("non serve")
    ind = _indice(tmp_path)
    assert IP.seleziona_contesto(ind, "P", "Qual è il limite?", 10_000_000, pianifica=mai)["corsia"] == 1


def test_anche_le_citazioni_seguono_il_piano():
    with EP.EpistemicStore(":memory:") as s:
        for nome, testo in (("Rules_7150.2.md", REGOLE), ("Handbook.md", GUIDA)):
            EP.compile_tier0(s, filename=nome, data=testo.encode())
        domanda = "Qual è il limite di complessità per le pompe?"
        prima = EP.build_verified_context(s, domanda, budget_chars=5500, top_k=10)
        assert LIMITE not in prima["context_text"]
        # Verice salva «Rules-7150.2.md» con un altro separatore: il documento è lo stesso
        dopo = EP.build_verified_context(s, domanda, budget_chars=5500, top_k=10, searches=[
            ("Rules-7150.2.md", "cyclomatic complexity"), ("Handbook.md", "recommend agile")])
        assert LIMITE in dopo["context_text"] and SCONSIGLIA in dopo["context_text"]
        assert {"Rules_7150.2.md", "Handbook.md"} <= {m["filename"] for m in dopo["span_map"].values()}


# ---------- La Chat ----------

def _chat(tmp_path, monkeypatch, domanda, piano, documenti=DOCUMENTI):
    chiamate = []

    def finto(motore, modello, messaggi, **kw):
        chiamate.append({"messaggi": messaggi, **kw})
        if kw.get("schema_json") is RM.SCHEMA_PIANO:
            if isinstance(piano, Exception):
                raise piano
            yield {"tipo": "testo", "testo": piano}
        else:
            yield {"tipo": "testo", "testo": "ok"}
        yield {"tipo": "fine", "motivo": "stop", "avvisi": [], "finestra": kw.get("finestra") or 8192}
    monkeypatch.setattr(server, "chat_stream", finto)
    monkeypatch.setattr(server, "TITOLO_DAL_MODELLO", False)
    app = server.crea_app(tmp_path / "dati", scopri_motori=lambda: [E4B], docker=False, rileva_hardware=_hw,
                          info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"})
    c = TestClient(app, base_url="http://127.0.0.1:7870", headers={"X-Verice": "1"})
    cartella = tmp_path / "doc"
    cartella.mkdir()
    for d in documenti:
        (cartella / d["nome"]).write_text(d["testo_intero"], encoding="utf-8")
    pid = c.post("/api/progetti", json={"nome": "Alfa", "cartella_locale": str(cartella)}).json()["id"]
    cid = c.post("/api/conversazioni", json={"modo": "chat", "progetto_id": pid}).json()["id"]
    r = c.post("/api/chat", json={"conversazione": cid, "testo": domanda})
    eventi = [json.loads(x[5:]) for x in r.text.splitlines() if x.startswith("data:")]
    assert eventi[-1]["tipo"] == "fine", eventi
    return chiamate


def test_la_chat_cerca_con_le_parole_del_piano_nella_stessa_finestra(tmp_path, monkeypatch):
    piano, risposta = _chat(tmp_path, monkeypatch, "Qual è il limite di complessità per le pompe?",
                            _risposta((1, "cyclomatic complexity"), (2, "cyclomatic complexity")))
    sistema = risposta["messaggi"][0]["content"]
    assert LIMITE in sistema and NOTA_PARZIALI in sistema
    assert piano["finestra"] == risposta["finestra"]         # altrimenti Ollama ricaricherebbe il modello
    assert len(sistema) <= budget_documenti_interi(server.TETTO_STORIA_CHAT) + 6000 + 2000


def test_senza_risposta_del_modello_la_chat_continua(tmp_path, monkeypatch):
    chiamate = _chat(tmp_path, monkeypatch, "Qual è il limite per le pompe?", RuntimeError("motore spento"))
    assert len(chiamate) == 2 and NOTA_PARZIALI in chiamate[-1]["messaggi"][0]["content"]


def test_domanda_semplice_nella_stessa_lingua_non_costa_una_chiamata_in_piu(tmp_path, monkeypatch):
    chiamate = _chat(tmp_path, monkeypatch, "What is the cyclomatic complexity limit in the rules?", "")
    assert len(chiamate) == 1 and LIMITE in chiamate[0]["messaggi"][0]["content"]


def test_il_documento_intero_fa_eccezione_e_senza_passaggi_non_si_avvisa(tmp_path, monkeypatch):
    corto = {"nome": "short.md", "testo_intero": "# Pumps\nThe pumps of the short note are for the users.\n"}
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    sistema = _chat(tmp_path / "a", monkeypatch, "Compare the pumps of the short note with the rules.",
                    _risposta((2, "cyclomatic complexity"), (3, "pumps")), [corto, *DOCUMENTI])[-1]["messaggi"][0]["content"]
    assert "Fanno eccezione, perché riportati per intero: «short.md»." in sistema
    sistema = _chat(tmp_path / "b", monkeypatch, "What are the pumps?", "", [corto])[-1]["messaggi"][0]["content"]
    assert NOTA_PARZIALI not in sistema


@pytest.mark.parametrize("numero, usate", [(1, False), (2, True)])
def test_avviso_e_ricerche_solo_se_il_documento_cercato_e_letto_a_passaggi(tmp_path, numero, usate):
    """Dal vero: con l'orario di un autobus già riportato intero, cercarvi citazioni e avvisare che il
    testo è parziale faceva sbagliare o rinunciare il modello."""
    cartella = tmp_path / "doc"
    cartella.mkdir()
    (cartella / "a_short.md").write_text("# Pumps\nThe pumps of the short note are for the users.\n", encoding="utf-8")
    (cartella / "b_rules.md").write_text(REGOLE, encoding="utf-8")
    pr = Progetti(tmp_path / "dati")
    pid = pr.crea("Alfa", cartella_locale=str(cartella))["id"]
    ricerche: list = []
    testo, _ = pr.contesto(pid, 8000, domanda="A cosa servono le pompe?", budget_interi=12000, ricerche=ricerche,
                           avvisa_parziali=True,
                           pianifica=lambda domanda, documenti: [(documenti[numero - 1]["nome"], "pumps")])
    assert "The pumps of the short note" in testo
    assert ricerche == ([("b_rules.md", "pumps")] if usate else [])
    assert (NOTA_PARZIALI in testo) is usate


@pytest.mark.parametrize("piano, primo, atteso", [
    ([], "a", False), ([], "b", True), ([], None, True),
    ([("a", "x")], "b", False), ([("a", "x"), ("b", "x")], "a", True), ([(None, "x")], "a", False),
    ([(None, "x")], None, True)])
def test_conta_solo_il_documento_di_cui_parla_la_domanda(piano, primo, atteso):
    assert IP._letti_in_parte([{"nome": "a"}, {"nome": "b"}], [{"nome": "a"}], piano, primo) is atteso
