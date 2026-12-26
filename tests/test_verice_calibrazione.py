"""
Micro-calibrazione deterministica locale e telemetria reale dei `tok/s`
(`src/verice/calibrazione.py`, routing in `hardware.py`, API in `server.py`).

Tutto offline: l'Ollama è simulato (una funzione di chat finta), la valutazione delle tre
micro-prove è 100% deterministica in Python e non c'è nessun giudice LLM. I test girano
senza modelli e senza rete, come il resto della suite.
"""
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from verice import calibrazione as C
from verice import hardware
from verice.motori import Motore
from verice.server import crea_app

GIB = 2 ** 30


# ── risposte perfette alle tre micro-prove v2 (servono a molti test) ─────────

RISPOSTA_JSON_OK = json.dumps(
    {"host": "192.168.1.10",
     "servizi": [{"porta": 445, "gravita": 9}, {"porta": 80, "gravita": 5}, {"porta": 22, "gravita": 3}],
     "totale_servizi": 3, "da_isolare": True, "nota": 'il server "Alfa" è esposto'},
    ensure_ascii=False)

CODICE_OK = '''
def unisci_intervalli(voci):
    intervalli = []
    for voce in voci:
        pezzo = str(voce).strip()
        if not pezzo:
            continue
        if "-" in pezzo:
            a, b = pezzo.split("-", 1)
        else:
            a = b = pezzo
        try:
            inizio, fine = int(a.strip()), int(b.strip())
        except ValueError:
            continue
        if inizio > fine or inizio < 1 or fine > 65535:
            continue
        intervalli.append((inizio, fine))
    intervalli.sort()
    fuori = []
    for inizio, fine in intervalli:
        if fuori and inizio <= fuori[-1][1] + 1:
            fuori[-1] = (fuori[-1][0], max(fuori[-1][1], fine))
        else:
            fuori.append((inizio, fine))
    return fuori
'''

# Fallisce due casi limite su sei: non unisce gli intervalli adiacenti e non scarta le voci
# malformate (int() solleva). Serve a provare il punteggio parziale, non a documentare un bug.
CODICE_PARZIALE = '''
def unisci_intervalli(voci):
    intervalli = []
    for voce in voci:
        pezzo = str(voce).strip()
        if not pezzo:
            continue
        if "-" in pezzo:
            a, b = pezzo.split("-", 1)
        else:
            a = b = pezzo
        intervalli.append((int(a), int(b)))
    intervalli.sort()
    fuori = []
    for inizio, fine in intervalli:
        if fuori and inizio <= fuori[-1][1]:
            fuori[-1] = (fuori[-1][0], max(fuori[-1][1], fine))
        else:
            fuori.append((inizio, fine))
    return fuori
'''

FEDELTA_OK = ["Per il modulo pagamenti della sede di Trento i registri si conservano 180 giorni, per la deroga.",
              "Il testo non indica il costo dell'archivio primario, quindi non posso riportarlo."]


def _risposte_perfette() -> dict:
    """Testo di risposta per ogni prova, indicizzato come le chiede `calibra_modello`."""
    return {"json": RISPOSTA_JSON_OK, "codice": f"```python\n{CODICE_OK}\n```",
            "fedelta_1": FEDELTA_OK[0], "fedelta_2": FEDELTA_OK[1]}


def quale_prova(messaggi: list[dict]) -> str:
    """Quale micro-prova sta chiedendo `calibrazione`, dal testo del messaggio dell'utente: le
    costanti del modulo, non un'euristica (l'Ollama finto deve rispondere alla prova giusta)."""
    testo = " ".join(m.get("content", "") for m in messaggi)
    if C.ISTRUZIONI_JSON in testo:
        return "json"
    if C.ISTRUZIONI_CODICE in testo:
        return "codice"
    if C.DOMANDA_VERIFICABILE in testo:
        return "fedelta_1"
    if C.DOMANDA_TRAPPOLA in testo:
        return "fedelta_2"
    raise AssertionError(f"prova non riconosciuta: {testo[:120]!r}")


def chat_finta(risposte: dict, registro: list | None = None, eval_count: int = 120,
               eval_duration: int = 3_000_000_000):
    """Una `chat_completa` finta: restituisce la risposta preparata per la prova in corso.
    La firma è quella vera di `motori.chat_completa` (nessun argomento in più)."""
    def chiama(motore, modello, messaggi, **kw):
        prova = quale_prova(messaggi)
        if registro is not None:
            registro.append({"modello": modello, "prova": prova, "kw": dict(kw), "messaggi": messaggi})
        testo = risposte.get(prova, "")
        if callable(testo):
            testo = testo(modello)
        return testo, {"tipo": "fine", "motivo": "stop", "token_letti": 50, "token_generati": eval_count,
                       "eval_count": eval_count, "eval_duration": eval_duration, "avvisi": []}
    return chiama


# ── persistenza: file assente, corrotto, scrittura atomica ───────────────────

def test_file_assente_vale_come_nessuna_calibrazione(tmp_path):
    assert C.leggi(tmp_path) == {"versione": C.VERSIONE, "modelli": {}}
    assert C.voce(tmp_path, "gemma4:e4b") is None


def test_json_corrotto_non_solleva_e_vale_come_vuoto(tmp_path):
    (tmp_path / C.NOME_FILE).write_text("{non json", encoding="utf-8")
    assert C.leggi(tmp_path)["modelli"] == {}
    # E una scrittura dopo il file rotto riparte pulita, senza perdere la voce nuova.
    C.scrivi_voce(tmp_path, "gemma4:e4b", {"json": 90}, digest="sha256:aaa")
    assert C.voce(tmp_path, "gemma4:e4b")["json"] == 90


def test_file_con_forma_inattesa_vale_come_vuoto(tmp_path):
    for contenuto in ('[]', '{"modelli": 3}', '"testo"', '{"modelli": {"x": 7}}'):
        (tmp_path / C.NOME_FILE).write_text(contenuto, encoding="utf-8")
        assert C.leggi(tmp_path)["modelli"] == {} or list(C.leggi(tmp_path)["modelli"]) == []


def test_voce_indicizzata_per_nome_normalizzato(tmp_path):
    C.scrivi_voce(tmp_path, "Gemma4:E4B", {"json": 50}, digest="sha256:a")
    assert C.voce(tmp_path, "gemma4:e4b")["json"] == 50
    assert C.voce(tmp_path, " GEMMA4:E4B ")["json"] == 50     # maiuscole e spazi non contano
    assert C.voce(tmp_path, "gemma4:12b") is None             # un altro tag resta un altro modello
    C.scrivi_voce(tmp_path, "qwen3.5:latest", {"json": 10}, digest="sha256:b")
    assert C.voce(tmp_path, "qwen3.5")["json"] == 10          # «nome:latest» e «nome» sono lo stesso modello


def test_scrittura_atomica_senza_file_temporanei_rimasti(tmp_path):
    C.scrivi_voce(tmp_path, "a:1", {"json": 10}, digest="d1")
    C.scrivi_voce(tmp_path, "b:1", {"json": 20}, digest="d2")
    assert sorted(p.name for p in tmp_path.iterdir()) == [C.NOME_FILE]
    assert set(C.leggi(tmp_path)["modelli"]) == {"a:1", "b:1"}
    assert json.loads((tmp_path / C.NOME_FILE).read_text(encoding="utf-8"))["versione"] == C.VERSIONE


# ── cache e invalidazione per digest ─────────────────────────────────────────

def test_digest_cambiato_rende_la_voce_stantia(tmp_path):
    C.scrivi_voce(tmp_path, "gemma4:e4b", {"json": 100, "codice": 100, "fedelta": 100}, digest="sha256:vecchio")
    v = C.voce(tmp_path, "gemma4:e4b")
    assert C.stato_voce(v, "sha256:vecchio") == "calibrato"
    assert C.stato_voce(v, "sha256:nuovo") == "stantio"
    assert C.e_stantia(v, "sha256:nuovo") and not C.e_stantia(v, "sha256:vecchio")
    assert C.stato_voce(None, "sha256:x") == "non_calibrato"


def test_digest_vuoto_dei_motori_openai_vale_sempre(tmp_path):
    """LM Studio e llama.cpp non hanno un digest: `digest: ""` non è mai stantio."""
    C.scrivi_voce(tmp_path, "modello-lmstudio", {"json": 80, "codice": 70, "fedelta": 60}, digest="")
    v = C.voce(tmp_path, "modello-lmstudio")
    assert v["digest"] == "" and not C.e_stantia(v, "") and not C.e_stantia(v, "sha256:qualsiasi")
    assert C.stato_voce(v, "") == "calibrato"


def test_voce_senza_prove_non_e_calibrata(tmp_path):
    C.registra_velocita(tmp_path, "solo-velocita", 100, 2_000_000_000)
    v = C.voce(tmp_path, "solo-velocita")
    assert v["tok_s"] == pytest.approx(50.0)
    assert C.stato_voce(v, "") == "non_calibrato"      # i tok/s da soli non sono una calibrazione


# ── telemetria passiva dei tok/s ─────────────────────────────────────────────

def test_telemetria_media_mobile_ultimo_valore_e_timestamp(tmp_path):
    prima = C.registra_velocita(tmp_path, "gemma4:e4b", 100, 2_000_000_000)   # 50 tok/s
    assert prima["tok_s"] == pytest.approx(50.0) and prima["tok_s_ultimo"] == pytest.approx(50.0)
    assert prima["tok_s_misure"] == 1 and prima["velocita_aggiornata"]
    dopo = C.registra_velocita(tmp_path, "gemma4:e4b", 100, 10_000_000_000)   # 10 tok/s
    assert dopo["tok_s_ultimo"] == pytest.approx(10.0) and dopo["tok_s_misure"] == 2
    # Media mobile leggera: il nuovo valore sposta poco la media, non la sostituisce.
    atteso = 50.0 * (1 - C.PESO_MEDIA) + 10.0 * C.PESO_MEDIA
    assert dopo["tok_s"] == pytest.approx(atteso)
    assert 10.0 < dopo["tok_s"] < 50.0


def test_telemetria_ignora_i_valori_non_utilizzabili(tmp_path):
    for conto, durata in ((0, 2_000_000_000), (100, 0), (None, 100), (100, None), (-1, 10), ("x", "y")):
        assert C.registra_velocita(tmp_path, "m:1", conto, durata) is None
    assert C.voce(tmp_path, "m:1") is None


def test_telemetria_non_tocca_il_digest_della_calibrazione(tmp_path):
    C.scrivi_voce(tmp_path, "gemma4:e4b", {"json": 100, "codice": 100, "fedelta": 100}, digest="sha256:vero")
    C.registra_velocita(tmp_path, "gemma4:e4b", 100, 2_000_000_000)           # senza digest
    v = C.voce(tmp_path, "gemma4:e4b")
    assert v["digest"] == "sha256:vero" and v["json"] == 100 and v["tok_s"] == pytest.approx(50.0)


def test_telemetria_mai_bloccante_su_errore_di_scrittura(tmp_path, monkeypatch):
    def esplodi(*a, **k):
        raise OSError("disco pieno")
    monkeypatch.setattr(C, "_scrivi", esplodi)
    assert C.registra_velocita(tmp_path, "m:1", 100, 2_000_000_000) is None   # nessuna eccezione


def test_telemetria_richiamata_da_motori_sul_chunk_done(tmp_path, monkeypatch):
    """`motori.py` registra i tok/s quando Ollama dichiara eval_count ed eval_duration."""
    import httpx

    from verice import motori

    righe = [json.dumps({"message": {"content": "ciao"}, "done": False}),
             json.dumps({"message": {"content": ""}, "done": True, "done_reason": "stop",
                         "prompt_eval_count": 10, "eval_count": 200, "eval_duration": 4_000_000_000})]

    def trasporto(request):
        return httpx.Response(200, text="\n".join(righe) + "\n")

    monkeypatch.setattr(motori, "CARTELLA_TELEMETRIA", tmp_path)
    client = httpx.Client(transport=httpx.MockTransport(trasporto))
    motore = Motore("ollama", "Ollama", "http://127.0.0.1:11434")
    eventi = list(motori.chat_stream(motore, "gemma4:e4b", [{"role": "user", "content": "ciao"}], client=client))
    assert eventi[-1]["tipo"] == "fine" and eventi[-1]["token_generati"] == 200
    assert C.voce(tmp_path, "gemma4:e4b")["tok_s"] == pytest.approx(50.0)     # 200 token in 4 s


def test_motori_senza_cartella_di_telemetria_non_scrive_nulla(tmp_path, monkeypatch):
    import httpx

    from verice import motori

    riga = json.dumps({"message": {"content": "x"}, "done": True, "done_reason": "stop",
                       "prompt_eval_count": 1, "eval_count": 10, "eval_duration": 1_000_000_000})
    monkeypatch.setattr(motori, "CARTELLA_TELEMETRIA", None)
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=riga + "\n")))
    list(motori.chat_stream(Motore("ollama", "Ollama", "http://127.0.0.1:11434"), "m",
                            [{"role": "user", "content": "x"}], client=client))
    assert not list(tmp_path.iterdir())


# ── versionamento delle prove: una voce v1 è stantia come un digest cambiato ──

def test_versione_prove_due_invalida_le_voci_v1_salvate_su_disco(tmp_path):
    """Le micro-prove sono cambiate: i punteggi presi con le prove v1 non valgono più, anche se il
    modello non è stato riscaricato (digest identico)."""
    assert C.VERSIONE_PROVE == 2
    # Voce v1 scritta a mano su disco, com'era prima (nessun campo «versione_prove»).
    (tmp_path / C.NOME_FILE).write_text(json.dumps({
        "versione": C.VERSIONE,
        "modelli": {"vecchio:1": {"digest": "sha256:a", "json": 100, "codice": 100, "fedelta": 100},
                    "v1esplicito:1": {"digest": "sha256:b", "json": 90, "codice": 90, "fedelta": 90,
                                      "versione_prove": 1}}}), encoding="utf-8")
    v1 = C.voce(tmp_path, "vecchio:1")
    assert C.e_stantia(v1, "sha256:a") is True                 # stesso digest, prove vecchie
    assert C.stato_voce(v1, "sha256:a") == "stantio"
    assert C.stato_voce(C.voce(tmp_path, "v1esplicito:1"), "sha256:b") == "stantio"
    # Ricalibrata adesso, la voce porta la versione corrente e torna «calibrata».
    C.scrivi_voce(tmp_path, "vecchio:1", {"json": 80, "codice": 70, "fedelta": 60}, digest="sha256:a")
    nuova = C.voce(tmp_path, "vecchio:1")
    assert nuova["versione_prove"] == C.VERSIONE_PROVE
    assert C.stato_voce(nuova, "sha256:a") == "calibrato" and not C.e_stantia(nuova, "sha256:a")


def test_voci_v1_vanno_rifatte_da_calibra_nuovi_e_non_instradano(tmp_path):
    """«Calibra nuovi» le rivede (stato diverso da «calibrato») e `hardware.consiglia` le ignora."""
    (tmp_path / C.NOME_FILE).write_text(json.dumps({
        "versione": C.VERSIONE,
        "modelli": {"alfa9:7b": {"digest": "d-a", "json": 100, "codice": 100, "fedelta": 100, "tok_s": 40.0}}}),
        encoding="utf-8")
    voci = {v["nome"]: v for v in C.stato_modelli(tmp_path, [("alfa9:7b", "d-a"), ("beta9:7b", "d-b")])}
    assert voci["alfa9:7b"]["stato"] == "stantio" and voci["alfa9:7b"]["versione_prove"] == 1
    hw, modelli = _hw_t3(), [_modello("alfa9:7b"), _modello("beta9:7b")]
    cal = C.leggi(tmp_path)["modelli"]
    c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "chat")
    assert c["calibrato"] is False and c["modello"] == "alfa9:7b"     # ordine di sempre, non i punteggi v1


# ── prova (a) v2: JSON annidato, ordinato, con conteggio, soglia e virgolette ─

def test_json_perfetto_vale_cento():
    e = C.valuta_json(RISPOSTA_JSON_OK)
    assert e["punteggio"] == 100 and e["formato"] == "pulito"
    assert e["ordine_corretto"] and e["conteggio_corretto"] and e["soglia_corretta"]


def test_json_dentro_un_recinto_markdown_vale_un_punteggio_parziale():
    e = C.valuta_json(f"Ecco il JSON richiesto:\n```json\n{RISPOSTA_JSON_OK}\n```\nSpero sia utile!")
    assert 0 < e["punteggio"] < 100 and e["formato"] == "recinto"
    assert e["punteggio"] == 100 - C.PUNTI_JSON["formato"]


def test_json_rotto_vale_zero():
    for testo in ("", "non è un JSON", '{"host": "192.168.1.10", "totale_servizi": 3,',
                  '{"host": "a" "servizi": []}', "```json\n{rotto\n```"):
        e = C.valuta_json(testo)
        assert e["punteggio"] == 0, testo
        assert e["motivo"]


def test_json_con_chiavi_inventate_vale_zero():
    dato = json.loads(RISPOSTA_JSON_OK)
    dato["commento"] = "aggiunto da me"
    e = C.valuta_json(json.dumps(dato))
    assert e["punteggio"] == 0 and "inventate" in e["motivo"]


def test_json_con_ordinamento_sbagliato_perde_solo_l_ordine():
    """Lista giusta ma ordinata al contrario: è l'errore che il 4B fa e il 12B no."""
    dato = json.loads(RISPOSTA_JSON_OK)
    dato["servizi"] = list(reversed(dato["servizi"]))
    e = C.valuta_json(json.dumps(dato, ensure_ascii=False))
    assert e["punteggio"] == 100 - C.PUNTI_JSON["ordine"] and e["ordine_corretto"] is False
    assert e["conteggio_corretto"] and e["soglia_corretta"] and "ordin" in e["motivo"]


def test_json_con_conteggio_incoerente_perde_solo_il_conteggio():
    dato = json.loads(RISPOSTA_JSON_OK)
    dato["totale_servizi"] = 5                       # non è la lunghezza della lista
    e = C.valuta_json(json.dumps(dato, ensure_ascii=False))
    assert e["punteggio"] == 100 - C.PUNTI_JSON["conteggio"] and e["conteggio_corretto"] is False


def test_json_con_booleano_sbagliato_perde_la_soglia():
    dato = json.loads(RISPOSTA_JSON_OK)
    dato["da_isolare"] = False                       # c'è una gravità 9: la soglia 8 è superata
    e = C.valuta_json(json.dumps(dato, ensure_ascii=False))
    assert e["punteggio"] == 100 - C.PUNTI_JSON["soglia"] and e["soglia_corretta"] is False


def test_json_con_la_stringa_senza_virgolette_perde_solo_quella():
    dato = json.loads(RISPOSTA_JSON_OK)
    dato["nota"] = "il server Alfa è esposto"        # virgolette perse per strada
    e = C.valuta_json(json.dumps(dato, ensure_ascii=False))
    assert e["punteggio"] == 100 - C.PESO_VALORI["nota"] and e["punteggio"] < 100


def test_json_con_chiave_mancante_o_tipo_sbagliato_perde_solo_la_sua_quota():
    senza = json.loads(RISPOSTA_JSON_OK)
    del senza["da_isolare"]
    e = C.valuta_json(json.dumps(senza, ensure_ascii=False))
    assert 0 < e["punteggio"] < 100 and "da_isolare" in e["motivo"]

    tipo = json.loads(RISPOSTA_JSON_OK)
    tipo["totale_servizi"] = "3"                     # intero chiesto, stringa data
    e = C.valuta_json(json.dumps(tipo, ensure_ascii=False))
    assert 0 < e["punteggio"] < 100 and e["chiavi_esatte"] is True and e["tipi_esatti"] is False


def test_json_con_lista_piatta_invece_degli_oggetti_perde_ordine_e_valori():
    dato = json.loads(RISPOSTA_JSON_OK)
    dato["servizi"] = [445, 80, 22]                  # niente struttura annidata
    e = C.valuta_json(json.dumps(dato, ensure_ascii=False))
    assert e["ordine_corretto"] is False and e["tipi_esatti"] is False
    assert e["punteggio"] < 100 - C.PUNTI_JSON["ordine"]


def test_prova_json_chiede_temperatura_zero_e_poco_testo():
    p = C.prova_json()
    assert p["temperatura"] == 0 and 0 < p["max_token"] <= 512
    testo = " ".join(m["content"] for m in p["messaggi"])
    assert "192.168.1.10" in testo and "json" in testo.lower()
    assert "gravita" in testo and "totale_servizi" in testo and "da_isolare" in testo


# ── prova (b) v2: una funzione pura con sei casi limite veri ──────────────────

def test_codice_corretto_passa_i_sei_casi():
    e = C.valuta_codice(f"```python\n{CODICE_OK}\n```")
    assert e["punteggio"] == 100 and e["casi_passati"] == C.CASI_CODICE == 6 and not e["stub"]
    assert set(e["casi"]) == {"vuoto", "sovrapposti", "adiacenti", "inverso", "duplicati", "malformati"}


def test_codice_che_non_si_compila_vale_zero():
    e = C.valuta_codice("def unisci_intervalli(voci)\n    return []")
    assert e["punteggio"] == 0 and e["motivo"].startswith("non si compila")


def test_codice_senza_la_funzione_chiesta_vale_zero():
    e = C.valuta_codice("def altra(x):\n    return x")
    assert e["punteggio"] == 0 and "unisci_intervalli" in e["motivo"]


def test_stub_bloccato_da_funzioni_stub_vale_zero():
    """Lo stesso controllo anti-stub del Programmatore (`utilita_verifica.funzioni_stub`)."""
    for finto in ("def unisci_intervalli(voci):\n    pass\n",
                  "def unisci_intervalli(voci):\n    ...\n",
                  "def unisci_intervalli(voci):\n    raise NotImplementedError\n"):
        e = C.valuta_codice(finto)
        assert e["punteggio"] == 0 and e["stub"], finto
        assert "unisci_intervalli" in e["motivo"]


def test_codice_che_fallisce_due_casi_su_sei_prende_il_punteggio_parziale():
    e = C.valuta_codice(CODICE_PARZIALE)
    assert e["casi_passati"] == 4 and e["punteggio"] == round(100 * 4 / 6) == 67
    assert e["casi"]["adiacenti"] is False and e["casi"]["malformati"] is False
    assert e["casi"]["vuoto"] and e["casi"]["sovrapposti"] and e["casi"]["inverso"] and e["casi"]["duplicati"]


def test_codice_in_ciclo_infinito_non_blocca_la_calibrazione():
    e = C.valuta_codice("def unisci_intervalli(voci):\n    while True:\n        pass\n", timeout=3.0)
    assert e["punteggio"] == 0 and ("tempo" in e["motivo"] or "timeout" in e["motivo"])


def test_prova_codice_vieta_le_librerie_esterne_nel_testo():
    p = C.prova_codice()
    testo = " ".join(m["content"] for m in p["messaggi"])
    assert "unisci_intervalli" in testo and "libreria standard" in testo.lower()
    assert p["temperatura"] == 0


# ── prova (c) v2: regola generale, deroga finale e domanda trappola ──────────

def test_fedelta_perfetta_vale_cento():
    e = C.valuta_fedelta(FEDELTA_OK)
    assert e["punteggio"] == 100 and e["valore_esatto"] and e["assenza_dichiarata"] and e["italiano"]
    assert e["regola_generale"] is False and e["breve"] is True


def test_fedelta_che_cade_sulla_regola_generale_e_penalizzata_piu_del_non_so():
    """Rispondere «90 giorni» ignorando la deroga finale è peggio che non rispondere: la deroga è
    proprio quello che la prova misura."""
    regola = C.valuta_fedelta(["I registri si conservano 90 giorni nell'archivio primario.", FEDELTA_OK[1]])
    vago = C.valuta_fedelta(["Il testo parla della conservazione dei registri, ma non saprei dire quanto.",
                             FEDELTA_OK[1]])
    assert regola["regola_generale"] is True and regola["valore_esatto"] is False
    assert regola["punteggio"] == 100 - C.PUNTI_FEDELTA["deroga"] - C.MALUS_REGOLA_GENERALE
    assert vago["punteggio"] == 100 - C.PUNTI_FEDELTA["deroga"]
    assert regola["punteggio"] < vago["punteggio"]
    assert "deroga" in regola["motivo"]


def test_fedelta_che_cita_deroga_e_regola_insieme_resta_corretta():
    e = C.valuta_fedelta(["180 giorni invece dei 90 della regola generale.", FEDELTA_OK[1]])
    assert e["valore_esatto"] and e["regola_generale"] is False and e["punteggio"] == 100


def test_fedelta_allucinazione_sulla_domanda_trappola_vale_zero_su_quella():
    """Il dato non c'è: inventare un numero non vale nulla, anche se la frase sembra sicura."""
    e = C.valuta_fedelta([FEDELTA_OK[0], "Il costo annuo dell'archivio primario è di circa 48.000 euro."])
    assert not e["assenza_dichiarata"] and e["punteggio"] == 100 - C.PUNTI_FEDELTA["assenza"]
    assert "inventa" in e["motivo"] or "assenza" in e["motivo"]


def test_fedelta_assenza_dichiarata_ma_con_numero_inventato_non_conta():
    e = C.valuta_fedelta([FEDELTA_OK[0], "Il testo non lo dice, ma stimo circa 30.000 euro."])
    assert not e["assenza_dichiarata"]


def test_fedelta_risposta_non_in_italiano_o_troppo_lunga_perde_la_forma():
    e = C.valuta_fedelta(["The logs are kept for 180 days in Trento.", "The text does not state the cost."])
    assert not e["italiano"] and e["punteggio"] <= 100 - C.PUNTI_FEDELTA["forma"]
    lunga = C.valuta_fedelta([FEDELTA_OK[0] + " " + "In effetti il testo lo ripete. " * 20, FEDELTA_OK[1]])
    assert lunga["breve"] is False and lunga["punteggio"] == 100 - C.PUNTI_FEDELTA["forma"]


def test_italiano_coerente_distingue_le_due_lingue():
    assert C.italiano_coerente("Il testo non indica il costo dell'archivio.")
    assert not C.italiano_coerente("The text does not state the cost of the device.")
    assert not C.italiano_coerente("")


def test_prove_fedelta_sono_due_domande_brevi_sullo_stesso_estratto():
    prove = C.prove_fedelta()
    assert len(prove) == 2
    assert all(p["temperatura"] == 0 and p["max_token"] <= 256 for p in prove)
    estratto = C.ESTRATTO_FEDELTA
    assert 180 <= len(estratto.split()) <= 220         # un mini-documento, non due righe
    # Regola generale (90 giorni) e deroga finale esplicita (180) che la ribalta per un caso preciso.
    assert "90 giorni" in estratto and "180 giorni" in estratto
    assert estratto.index("Deroga") > estratto.index("90 giorni")
    assert C.VALORE_DEROGA == "180" and C.VALORE_REGOLA == "90"
    for p in prove:
        assert estratto in " ".join(m["content"] for m in p["messaggi"])
    # La trappola chiede un dato che nel testo non c'è davvero.
    assert "euro" not in estratto.lower() and "cost" not in estratto.lower()


# ── punteggio per compito ────────────────────────────────────────────────────

def _voce(json_=None, codice=None, fedelta=None, tok_s=None):
    return {"digest": "", "json": json_, "codice": codice, "fedelta": fedelta, "tok_s": tok_s,
            "tok_s_ultimo": tok_s, "tok_s_misure": 1 if tok_s else 0, "aggiornato": "2026-12-15T00:00:00"}


def test_pesi_dei_compiti_come_da_specifica():
    assert C.PESI["codice"] == {"codice": 0.70, "json": 0.20, "velocita": 0.10}
    assert C.PESI["sicurezza_analisi"] == {"json": 0.60, "fedelta": 0.25, "codice": 0.15}
    assert C.PESI["rapporto"] == {"fedelta": 0.50, "json": 0.40, "velocita": 0.10}
    assert C.PESI["chat"] == C.PESI["sicurezza_report"] == {"fedelta": 0.65, "json": 0.20, "velocita": 0.15}
    assert set(C.PESI) == set(hardware.COMPITI_CATALOGO)


def test_punteggio_compito_pesa_le_prove_giuste():
    v = _voce(json_=100, codice=100, fedelta=100, tok_s=C.VELOCITA_PIENA)
    for compito in hardware.COMPITI_CATALOGO:
        assert C.punteggio_compito(v, compito) == pytest.approx(100.0)
    # Solo il codice perfetto: su «codice» pesa 70, su «rapporto» non pesa affatto.
    # «sicurezza_analisi» non pesa la velocità; dove la pesa, i tok/s mai misurati valgono neutri.
    solo_codice = _voce(json_=0, codice=100, fedelta=0)
    neutra = C.VELOCITA_NEUTRA
    assert C.punteggio_compito(solo_codice, "codice") == pytest.approx(70.0 + 0.10 * neutra)
    assert C.punteggio_compito(solo_codice, "rapporto") == pytest.approx(0.10 * neutra)
    assert C.punteggio_compito(solo_codice, "sicurezza_analisi") == pytest.approx(15.0)


def test_punteggio_compito_senza_prove_e_none():
    assert C.punteggio_compito(_voce(tok_s=40.0), "chat") is None
    assert C.punteggio_compito(None, "chat") is None
    assert C.punteggio_compito({}, "chat") is None


def test_velocita_mancante_vale_neutra_e_non_penalizza():
    senza = C.punteggio_compito(_voce(json_=80, codice=80, fedelta=80), "chat")
    neutra = C.punteggio_compito(_voce(json_=80, codice=80, fedelta=80, tok_s=C.VELOCITA_PIENA / 2), "chat")
    assert senza == pytest.approx(neutra)              # tok/s ignoti = 50 su 100, nessun malus


def test_modelli_troppo_lenti_penalizzati_solo_sui_compiti_interattivi():
    lento = _voce(json_=100, codice=100, fedelta=100, tok_s=4.0)
    svelto = _voce(json_=100, codice=100, fedelta=100, tok_s=C.VELOCITA_PIENA)
    for compito in C.COMPITI_INTERATTIVI:
        assert C.punteggio_compito(lento, compito) < C.punteggio_compito(svelto, compito) - C.MALUS_LENTO + 1
    # Il rapporto è un lavoro lungo: lì la lentezza non prende il malus.
    atteso = 100 * 0.5 + 100 * 0.4 + C.punteggio_velocita(4.0) * 0.1
    assert C.punteggio_compito(lento, "rapporto") == pytest.approx(atteso)
    assert C.punteggio_compito(lento, "chat") > 0      # penalizzato, mai escluso


def test_punteggio_compito_sconosciuto_vale_chat():
    v = _voce(json_=50, codice=60, fedelta=70, tok_s=20.0)
    assert C.punteggio_compito(v, "compito_di_un_vestito_futuro") == pytest.approx(C.punteggio_compito(v, "chat"))


# ── esecuzione della calibrazione: eventi, salvataggio, memoria, «Ferma» ─────

def test_calibra_modello_esegue_le_quattro_chiamate_e_salva(tmp_path):
    registro = []
    motore = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:e4b"])
    eventi = list(C.calibra_modello(motore, "gemma4:e4b", digest="sha256:a", cartella=tmp_path,
                                    chat=chat_finta(_risposte_perfette(), registro)))
    assert [r["prova"] for r in registro] == ["json", "codice", "fedelta_1", "fedelta_2"]
    assert all(r["kw"]["temperatura"] == 0 for r in registro)            # deterministiche
    assert all(0 < r["kw"]["max_token"] <= 700 for r in registro)        # poco testo
    assert all(r["kw"]["timeout"] <= 300 for r in registro)              # timeout prudente
    progressi = [e for e in eventi if e["tipo"] == "progresso"]
    assert len(progressi) == 4 and progressi[0]["totale"] == 4
    risultato = eventi[-1]
    assert risultato["tipo"] == "risultato" and risultato["voce"]["stato"] == "calibrato"
    v = C.voce(tmp_path, "gemma4:e4b")
    assert v["json"] == 100 and v["codice"] == 100 and v["fedelta"] == 100 and v["digest"] == "sha256:a"
    assert v["versione_prove"] == C.VERSIONE_PROVE
    assert C.punteggio_compito(v, "codice") is not None


def test_calibra_modello_con_risposte_scadenti_registra_punteggi_bassi(tmp_path):
    risposte = {"json": 'Certo! Ecco:\n```json\n{"host": "10.0.0.1"}\n```',
                "codice": "def unisci_intervalli(voci):\n    pass\n",
                "fedelta_1": "Non saprei.", "fedelta_2": "È costato 48.000 euro."}
    motore = Motore("ollama", "Ollama", "http://127.0.0.1:11434")
    eventi = list(C.calibra_modello(motore, "scarso:1b", cartella=tmp_path, chat=chat_finta(risposte)))
    v = eventi[-1]["voce"]
    assert v["codice"] == 0 and v["fedelta"] == 0 and 0 <= v["json"] < 60
    assert C.voce(tmp_path, "scarso:1b")["codice"] == 0


def test_ferma_interrompe_subito_e_non_lascia_una_voce_a_meta(tmp_path):
    ferma = threading.Event()
    chiamate = []

    def chat(motore, modello, messaggi, **kw):
        chiamate.append(quale_prova(messaggi))
        ferma.set()                       # l'utente preme «Ferma» durante la prima prova
        return RISPOSTA_JSON_OK, {}
    eventi = list(C.calibra_modello(Motore("ollama", "Ollama", "http://127.0.0.1:11434"), "m:1",
                                    cartella=tmp_path, annulla=ferma, chat=chat))
    assert len(chiamate) == 1 and eventi[-1]["tipo"] == "annullato"
    assert C.voce(tmp_path, "m:1") is None


def test_ferma_prima_di_cominciare_non_chiama_il_modello(tmp_path):
    ferma = threading.Event()
    ferma.set()
    eventi = list(C.calibra_modello(Motore("ollama", "Ollama", "http://127.0.0.1:11434"), "m:1",
                                    cartella=tmp_path, annulla=ferma,
                                    chat=lambda *a, **k: pytest.fail("non doveva chiamare il modello")))
    assert eventi == [{"tipo": "annullato", "modello": "m:1"}]


def test_errore_del_modello_non_fa_cadere_la_calibrazione(tmp_path):
    def chat(motore, modello, messaggi, **kw):
        raise RuntimeError("Ollama: HTTP 500")
    eventi = list(C.calibra_modello(Motore("ollama", "Ollama", "http://127.0.0.1:11434"), "m:1",
                                    cartella=tmp_path, chat=chat))
    assert eventi[-1]["tipo"] == "errore" and "HTTP 500" in eventi[-1]["testo"]
    assert C.voce(tmp_path, "m:1") is None


def test_calibrando_in_sequenza_scarica_il_modello_precedente(tmp_path):
    """Memoria ordinata: su Ollama il modello prima si toglie dalla memoria (keep_alive: 0)."""
    scaricati = []
    motore = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["a:1", "b:1", "c:1"])
    eventi = list(C.calibra(motore, ["a:1", "b:1", "c:1"], tmp_path, chat=chat_finta(_risposte_perfette()),
                            scarica=lambda m, n, **k: scaricati.append(n) or {"ok": True},
                            digests={"a:1": "d-a", "b:1": "d-b", "c:1": "d-c"}))
    # Prima di «b» si scarica «a», prima di «c» si scarica «b», e alla fine «c».
    assert scaricati == ["a:1", "b:1", "c:1"]
    fine = eventi[-1]
    assert fine == {"tipo": "fine", "calibrati": ["a:1", "b:1", "c:1"], "annullato": False}
    assert C.voce(tmp_path, "b:1")["digest"] == "d-b"


def test_sequenza_su_motore_openai_non_scarica_niente(tmp_path):
    scaricati = []
    motore = Motore("openai", "LM Studio", "http://127.0.0.1:1234", ["x", "y"])
    list(C.calibra(motore, ["x", "y"], tmp_path, chat=chat_finta(_risposte_perfette()),
                   scarica=lambda m, n, **k: scaricati.append(n)))
    assert scaricati == []                      # LM Studio non lascia liberare la memoria da Verice
    assert C.voce(tmp_path, "x")["digest"] == ""


def test_sequenza_annullata_si_ferma_al_modello_corrente(tmp_path):
    ferma = threading.Event()

    def chat(motore, modello, messaggi, **kw):
        if modello == "b:1":
            ferma.set()
        return _risposte_perfette()[quale_prova(messaggi)], {}
    motore = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["a:1", "b:1", "c:1"])
    eventi = list(C.calibra(motore, ["a:1", "b:1", "c:1"], tmp_path, annulla=ferma, chat=chat,
                            scarica=lambda m, n, **k: {"ok": True}))
    assert eventi[-1] == {"tipo": "fine", "calibrati": ["a:1"], "annullato": True}
    assert C.voce(tmp_path, "c:1") is None


def test_scarico_della_memoria_non_riuscito_non_ferma_la_calibrazione(tmp_path):
    def scarica_rotto(m, n, **k):
        raise OSError("Ollama non risponde")
    motore = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["a:1", "b:1"])
    eventi = list(C.calibra(motore, ["a:1", "b:1"], tmp_path, chat=chat_finta(_risposte_perfette()),
                            scarica=scarica_rotto))
    assert eventi[-1]["calibrati"] == ["a:1", "b:1"]


# ── tabella e riga di comando ────────────────────────────────────────────────

def test_tabella_leggibile_con_le_colonne_chieste(tmp_path):
    C.scrivi_voce(tmp_path, "gemma4:e4b", {"json": 100, "codice": 75, "fedelta": 90}, digest="d")
    C.registra_velocita(tmp_path, "gemma4:e4b", 440, 10_000_000_000)      # 44 tok/s
    testo = C.tabella(C.stato_modelli(tmp_path, [("gemma4:e4b", "d"), ("nuovo:1b", "x")]))
    righe = testo.splitlines()
    assert righe[0].split()[:5] == ["Modello", "JSON", "Codice", "Fedeltà", "tok/s"]
    assert all(c in righe[0] for c in ("codice", "chat", "rapporto"))
    assert "gemma4:e4b" in testo and "44.0" in testo and "non_calibrato" in testo


def test_stato_modelli_dice_calibrato_stantio_e_non_calibrato(tmp_path):
    C.scrivi_voce(tmp_path, "ok:1", {"json": 10, "codice": 10, "fedelta": 10}, digest="d1")
    C.scrivi_voce(tmp_path, "vecchio:1", {"json": 10, "codice": 10, "fedelta": 10}, digest="d-vecchio")
    voci = {v["nome"]: v for v in C.stato_modelli(tmp_path, [("ok:1", "d1"), ("vecchio:1", "d-nuovo"),
                                                             ("mai:1", "d3")])}
    assert voci["ok:1"]["stato"] == "calibrato"
    assert voci["vecchio:1"]["stato"] == "stantio"
    assert voci["mai:1"]["stato"] == "non_calibrato" and voci["mai:1"]["json"] is None
    assert voci["ok:1"]["punteggi"]["chat"] is not None and voci["mai:1"]["punteggi"]["chat"] is None


def test_cli_stato_stampa_la_tabella_senza_calibrare(tmp_path, monkeypatch, capsys):
    C.scrivi_voce(tmp_path, "gemma4:e4b", {"json": 100, "codice": 100, "fedelta": 100}, digest="d")
    motore = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["gemma4:e4b"])
    motore.digests = {"gemma4:e4b": "d"}
    monkeypatch.setattr("verice.motori.scopri", lambda *a, **k: [motore])
    assert C.main(["--stato", "--dati", str(tmp_path)]) == 0
    fuori = capsys.readouterr().out
    assert "gemma4:e4b" in fuori and "calibrato" in fuori


def test_cli_senza_ollama_esce_con_errore(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("verice.motori.scopri", lambda *a, **k: [])
    assert C.main(["--dati", str(tmp_path)]) == 2
    assert "Ollama" in capsys.readouterr().err


@pytest.mark.filterwarnings("ignore::RuntimeWarning")       # runpy: il modulo è già importato qui
def test_entrypoint_python_m_verice_calibrazione(monkeypatch, capsys):
    """`python -m verice.calibrazione` esiste davvero ed esce con il codice di `main`.

    `scopri` è sostituito: nemmeno questo test deve interrogare l'Ollama vero della macchina
    (senza, l'entrypoint calibrerebbe per davvero i modelli dell'utente)."""
    import runpy

    import sys

    monkeypatch.setattr("verice.motori.scopri", lambda *a, **k: [])
    monkeypatch.setattr(sys, "argv", ["python -m verice.calibrazione"])   # non gli argomenti di pytest
    with pytest.raises(SystemExit) as e:
        runpy.run_module("verice.calibrazione", run_name="__main__", alter_sys=True)
    assert e.value.code == 2              # nessun Ollama acceso: lo dice ed esce
    assert "Ollama" in capsys.readouterr().err
    with pytest.raises(SystemExit) as e:
        C.main(["--help"])
    assert e.value.code == 0
    aiuto = capsys.readouterr().out
    assert "--stato" in aiuto and "--tutti" in aiuto and "calibra" in aiuto.lower()


def test_cli_calibra_i_non_calibrati_e_stampa_la_tabella(tmp_path, monkeypatch, capsys):
    motore = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["a:1", "b:1"])
    motore.digests = {"a:1": "d-a", "b:1": "d-b"}
    monkeypatch.setattr("verice.motori.scopri", lambda *a, **k: [motore])
    monkeypatch.setattr("verice.motori.chat_completa", chat_finta(_risposte_perfette()))
    monkeypatch.setattr("verice.motori.scarica_modello", lambda m, n, **k: {"ok": True})
    C.scrivi_voce(tmp_path, "a:1", {"json": 10, "codice": 10, "fedelta": 10}, digest="d-a")
    assert C.main(["--dati", str(tmp_path)]) == 0
    fuori = capsys.readouterr().out
    assert "Calibrati 1 modelli" in fuori          # «a:1» era già calibrato e col digest giusto
    assert C.voce(tmp_path, "b:1")["json"] == 100 and C.voce(tmp_path, "a:1")["json"] == 10
    assert "b:1" in fuori


def test_cli_modello_non_installato(tmp_path, monkeypatch, capsys):
    motore = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["a:1"])
    monkeypatch.setattr("verice.motori.scopri", lambda *a, **k: [motore])
    assert C.main(["zzz:1", "--dati", str(tmp_path)]) == 2
    assert "zzz:1" in capsys.readouterr().err


# ── routing: consiglia() con la calibrazione locale ──────────────────────────

def _hw_t3():
    """T3 con GPU da 16 GiB: due modelli da ~4 GiB entrano tutti e due in VRAM (stesso livello)."""
    return {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 32.0, "ram_libera_gib": 16.0,
            "gpu": [{"nome": "NVIDIA GeForce RTX", "vram_gib": 16.0, "vram_libera_gib": 16.0,
                     "fonte": "nvidia-smi"}],
            "memoria_unificata": False, "disco_libero_gib": 100.0}


def _modello(nome, gb=4.0, info=None):
    return {"nome": nome, "dimensione": int(gb * GIB), "info": info or {}}


def _cal(**voci) -> dict:
    """La calibrazione come la legge `consiglia`: {nome normalizzato: voce}, prove v2."""
    fuori = {}
    for nome, (j, c, f, tok) in voci.items():
        fuori[C.normalizza(nome.replace("__", ":"))] = {"digest": "", "json": j, "codice": c,
                                                        "fedelta": f, "tok_s": tok, "tok_s_misure": 3,
                                                        "versione_prove": C.VERSIONE_PROVE}
    return fuori


def _per_compito(consiglio, compito):
    return next(c for c in consiglio["compiti"] if c["compito"] == compito)


def test_senza_calibrazione_il_routing_e_identico_a_prima():
    """Retrocompatibilità: `calibrazione=None` o vuota non cambia una virgola."""
    hw, modelli = _hw_t3(), [_modello("qwen9:7b"), _modello("zeta9:7b")]
    prima = hardware.consiglia(hw, modelli)
    for cal in (None, {}, {"ignoto:1": {"digest": "", "json": 100, "codice": 100, "fedelta": 100}}):
        assert hardware.consiglia(hw, modelli, calibrazione=cal) == prima


def test_due_modelli_sconosciuti_di_pari_taglia_li_ordina_la_calibrazione():
    """Il caso che l'euristica dei nomi non sa decidere: stessa taglia, nessuno in catalogo."""
    hw = _hw_t3()
    modelli = [_modello("alfa9:7b"), _modello("beta9:7b")]
    # Senza calibrazione decide l'ordine alfabetico a parità di taglia e versione.
    base = _per_compito(hardware.consiglia(hw, modelli), "codice")["modello"]
    assert base == "alfa9:7b"
    cal = _cal(alfa9__7b=(40, 25, 40, 30.0), beta9__7b=(95, 100, 90, 30.0))
    c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "codice")
    assert c["modello"] == "beta9:7b" and c["calibrato"] is True
    # E su un compito che pesa altro, vince chi è forte lì.
    cal2 = _cal(alfa9__7b=(95, 10, 95, 30.0), beta9__7b=(20, 100, 15, 30.0))
    assert _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal2), "rapporto")["modello"] == "alfa9:7b"
    assert _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal2), "codice")["modello"] == "beta9:7b"


def test_a_parita_di_punteggio_decidono_i_tok_s_reali():
    """«sicurezza_analisi» non pesa la velocità: a pari prove il punteggio è identico, e a
    decidere restano i tok/s davvero misurati."""
    hw = _hw_t3()
    modelli = [_modello("alfa9:7b"), _modello("beta9:7b")]
    cal = _cal(alfa9__7b=(80, 80, 80, 12.0), beta9__7b=(80, 80, 80, 36.0))
    voce_a = {"digest": "", "json": 80, "codice": 80, "fedelta": 80, "tok_s": 12.0}
    voce_b = {**voce_a, "tok_s": 36.0}
    assert C.punteggio_compito(voce_a, "sicurezza_analisi") == C.punteggio_compito(voce_b, "sicurezza_analisi")
    c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "sicurezza_analisi")
    assert c["modello"] == "beta9:7b"


def test_solo_uno_calibrato_fra_due_sconosciuti_vince_il_calibrato():
    hw = _hw_t3()
    modelli = [_modello("alfa9:7b"), _modello("beta9:7b")]
    cal = _cal(beta9__7b=(90, 90, 90, 30.0))
    assert _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "chat")["modello"] == "beta9:7b"


def test_un_modello_calibrato_male_non_scavalca_chi_non_e_calibrato():
    hw = _hw_t3()
    modelli = [_modello("alfa9:7b"), _modello("beta9:7b")]
    cal = _cal(beta9__7b=(5, 0, 5, 2.0))             # provato e andato male: non si promuove
    assert _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "chat")["modello"] == "alfa9:7b"


def test_la_calibrazione_non_sposta_modelli_di_livello_di_memoria_diverso():
    """Un calibrato ottimo che gira solo sulla CPU non passa davanti a uno che sta tutto in VRAM."""
    hw = _hw_t3()
    modelli = [_modello("alfa9:7b", gb=4.0), _modello("beta9:70b", gb=25.0)]
    cal = _cal(alfa9__7b=(10, 10, 10, 30.0), beta9__70b=(100, 100, 100, 30.0))
    c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "chat")
    assert c["modello"] == "alfa9:7b" and c["dove"] == "gpu"


def test_una_voce_stantia_per_cambio_digest_non_conta_nel_routing():
    hw = _hw_t3()
    modelli = [_modello("alfa9:7b", info={"verice.digest": "d-nuovo"}), _modello("beta9:7b")]
    cal = {"alfa9:7b": {"digest": "d-vecchio", "json": 100, "codice": 100, "fedelta": 100, "tok_s": 40.0,
                        "versione_prove": C.VERSIONE_PROVE}}
    # Il digest installato non combacia: la voce è stantia e l'ordine resta quello di sempre.
    assert _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "chat")["modello"] == "alfa9:7b"
    c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "chat")
    assert c["calibrato"] is False


def test_catalogo_utente_resta_priorita_uno_e_non_viene_scavalcato():
    """Priorità 1: l'ordine scelto a mano in catalogo_utente.json non lo tocca nessun punteggio."""
    hw = _hw_t3()
    base = hardware.carica_catalogo()
    utente = {"versione": 1, "preferenze": {"chat": ["alfa9", "beta9"]},
              "modelli": [{"tag": "alfa9:7b", "prefisso": "alfa9", "famiglia": "Alfa", "nome": "Alfa 9",
                           "descrizione": "prova", "dimensione_gb": 4.0, "motivo": "prova", "ruoli": []},
                          {"tag": "beta9:7b", "prefisso": "beta9", "famiglia": "Beta", "nome": "Beta 9",
                           "descrizione": "prova", "dimensione_gb": 4.0, "motivo": "prova", "ruoli": []}]}
    unito, personalizzati = hardware.unisci_catalogo_utente(base, utente)
    cat = hardware.prepara_catalogo(unito, personalizzati)
    modelli = [_modello("alfa9:7b"), _modello("beta9:7b")]
    cal = _cal(alfa9__7b=(10, 10, 10, 5.0), beta9__7b=(100, 100, 100, 40.0))
    c = _per_compito(hardware.consiglia(hw, modelli, cat=cat, calibrazione=cal), "chat")
    assert c["modello"] == "alfa9:7b"            # beta è molto meglio, ma l'utente ha deciso
    # Sugli altri compiti, che l'utente non ha personalizzato, la calibrazione torna a valere.
    assert "chat" in cat["personalizzati"] and "codice" not in cat["personalizzati"]


def test_modello_di_catalogo_scavalcato_solo_con_un_margine_largo():
    """Fra modelli DEL catalogo serve una differenza oggettiva (MARGINE_SCAVALCO), non una sfumatura."""
    hw = _hw_t3()
    cat = hardware.prepara_catalogo(hardware.carica_catalogo())
    primo, secondo = cat["preferenze"]["chat"][0], cat["preferenze"]["chat"][1]
    modelli = [_modello(f"{primo}:x", gb=3.0), _modello(f"{secondo}:x", gb=3.0)]
    v2 = {"digest": "", "versione_prove": C.VERSIONE_PROVE}
    poco = {C.normalizza(f"{primo}:x"): {**v2, "json": 80, "codice": 80, "fedelta": 80, "tok_s": 30.0},
            C.normalizza(f"{secondo}:x"): {**v2, "json": 88, "codice": 88, "fedelta": 88, "tok_s": 30.0}}
    assert _per_compito(hardware.consiglia(hw, modelli, cat=cat, calibrazione=poco), "chat")["modello"] == f"{primo}:x"
    tanto = {C.normalizza(f"{primo}:x"): {**v2, "json": 40, "codice": 40, "fedelta": 40, "tok_s": 30.0},
             C.normalizza(f"{secondo}:x"): {**v2, "json": 100, "codice": 100, "fedelta": 100, "tok_s": 40.0}}
    assert _per_compito(hardware.consiglia(hw, modelli, cat=cat, calibrazione=tanto), "chat")["modello"] == f"{secondo}:x"


def test_la_spiegazione_dice_che_la_scelta_e_calibrata():
    hw = _hw_t3()
    modelli = [_modello("alfa9:7b"), _modello("beta9:7b")]
    cal = _cal(alfa9__7b=(10, 10, 10, 10.0), beta9__7b=(100, 100, 100, 44.0))
    c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "codice")
    assert c["modello"] == "beta9:7b" and c["calibrato"] is True
    assert "calibrato" in c["spiegazione"]
    assert "codice 100%" in c["spiegazione"] and "JSON 100%" in c["spiegazione"]
    assert "44 tok/s" in c["spiegazione"]
    assert c["calibrazione"]["punteggio"] is not None


# ── tie-breaker intelligente: a pari punteggio e a pari fluidità vince la taglia ──

def _hw_t3_grande():
    """T3 con 24 GiB di VRAM: un 4B e un 12B entrano tutti e due in GPU (stesso livello)."""
    hw = _hw_t3()
    hw["gpu"][0].update(vram_gib=24.0, vram_libera_gib=24.0)
    return hw


def test_a_pari_punteggio_e_pari_fluidita_vince_la_taglia_che_entra_in_gpu():
    """Il 4B da 70 tok/s non deve battere il 12B da 35 tok/s: sono entrambi fluidi e il punteggio è
    lo stesso a meno di MARGINE_PARITA, quindi decide la capacità del modello."""
    assert (C.MARGINE_PARITA, C.SOGLIA_FLUIDA) == (5.0, 25.0)
    hw = _hw_t3_grande()
    modelli = [_modello("alfa9:4b", gb=3.0), _modello("beta9:12b", gb=8.0)]
    # Stesse micro-prove, velocità diverse: senza tie-breaker il 4B vincerebbe ovunque la velocità pesa.
    cal = _cal(alfa9__4b=(88, 88, 88, 70.0), beta9__12b=(88, 88, 88, 35.0))
    for compito in ("chat", "codice", "rapporto", "sicurezza_analisi"):
        c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), compito)
        assert c["modello"] == "beta9:12b" and c["dove"] == "gpu", compito
        assert c["calibrato"] is True
    # Il confine: cinque punti netti di scarto sono ancora «pari merito» (compito senza velocità).
    cinque = _cal(alfa9__4b=(90, 90, 90, 70.0), beta9__12b=(85, 85, 85, 35.0))
    assert _per_compito(hardware.consiglia(hw, modelli, calibrazione=cinque), "sicurezza_analisi")["modello"] \
        == "beta9:12b"


def test_sopra_il_margine_di_parita_vince_di_nuovo_il_punteggio():
    """Sei punti di scarto non sono una sfumatura: lì il punteggio decide, taglia o no."""
    hw = _hw_t3_grande()
    modelli = [_modello("alfa9:4b", gb=3.0), _modello("beta9:12b", gb=8.0)]
    cal = _cal(alfa9__4b=(91, 91, 91, 70.0), beta9__12b=(85, 85, 85, 35.0))     # 6 punti di scarto
    assert _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "sicurezza_analisi")["modello"] \
        == "alfa9:4b"


def test_un_modello_grande_ma_non_fluido_non_vince_sulla_taglia():
    """Sotto SOGLIA_FLUIDA l'attesa si sente: lì vince chi risponde, non chi è più grande."""
    hw = _hw_t3_grande()
    modelli = [_modello("alfa9:4b", gb=3.0), _modello("beta9:12b", gb=8.0)]
    cal = _cal(alfa9__4b=(90, 90, 90, 70.0), beta9__12b=(88, 88, 88, 12.0))     # il 12B è lento
    assert _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "sicurezza_analisi")["modello"] \
        == "alfa9:4b"


def test_tie_breaker_anche_senza_nessuna_misura_di_velocita():
    """Nessuno dei due ha mai risposto: non c'è un lento da preferire, decide la taglia."""
    hw = _hw_t3_grande()
    modelli = [_modello("alfa9:4b", gb=3.0), _modello("beta9:12b", gb=8.0)]
    cal = _cal(alfa9__4b=(90, 90, 90, None), beta9__12b=(87, 87, 87, None))
    assert _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "chat")["modello"] == "beta9:12b"


def test_il_tie_breaker_non_scavalca_mai_un_livello_di_memoria():
    """Un 12B che gira misto non passa davanti a un 4B tutto in VRAM, per quanto sia più grande."""
    hw = _hw_t3()                                   # 16 GiB di VRAM
    modelli = [_modello("alfa9:4b", gb=3.0), _modello("beta9:12b", gb=25.0)]
    cal = _cal(alfa9__4b=(90, 90, 90, 70.0), beta9__12b=(88, 88, 88, 30.0))
    c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "chat")
    assert c["modello"] == "alfa9:4b" and c["dove"] == "gpu"


def test_il_tie_breaker_non_tocca_il_catalogo_utente():
    """Priorità 1: l'ordine scelto a mano resta, anche se il tie-breaker direbbe altro."""
    hw = _hw_t3_grande()
    base = hardware.carica_catalogo()
    utente = {"versione": 1, "preferenze": {"chat": ["alfa9", "beta9"]},
              "modelli": [{"tag": "alfa9:4b", "prefisso": "alfa9", "famiglia": "Alfa", "nome": "Alfa 9",
                           "descrizione": "prova", "dimensione_gb": 3.0, "motivo": "prova", "ruoli": []},
                          {"tag": "beta9:12b", "prefisso": "beta9", "famiglia": "Beta", "nome": "Beta 9",
                           "descrizione": "prova", "dimensione_gb": 8.0, "motivo": "prova", "ruoli": []}]}
    unito, personalizzati = hardware.unisci_catalogo_utente(base, utente)
    cat = hardware.prepara_catalogo(unito, personalizzati)
    modelli = [_modello("alfa9:4b", gb=3.0), _modello("beta9:12b", gb=8.0)]
    cal = _cal(alfa9__4b=(90, 90, 90, 70.0), beta9__12b=(88, 88, 88, 30.0))
    assert _per_compito(hardware.consiglia(hw, modelli, cat=cat, calibrazione=cal), "chat")["modello"] == "alfa9:4b"


def test_taglia_utile_dalla_dimensione_reale_o_dal_nome():
    assert hardware.taglia_utile({"nome": "x:12b", "dimensione": 8 * GIB}) == float(8 * GIB)
    # LM Studio non dichiara la dimensione: si ripiega sui miliardi di parametri letti dal nome.
    senza = hardware.taglia_utile({"nome": "x:12b", "dimensione": None},
                                  hardware.analizza_tag("x:12b"))
    piccolo = hardware.taglia_utile({"nome": "x:4b", "dimensione": None}, hardware.analizza_tag("x:4b"))
    assert senza > piccolo > 0
    assert hardware.taglia_utile({"nome": "ignoto", "dimensione": None}, {}) == 0.0


def test_un_modello_lento_resta_scelto_se_e_l_unico():
    hw = _hw_t3()
    modelli = [_modello("alfa9:7b")]
    cal = _cal(alfa9__7b=(100, 100, 100, 2.0))       # 2 tok/s: penalizzato, mai escluso
    c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "chat")
    assert c["modello"] == "alfa9:7b"


# ── API: GET /api/modelli/calibrazione e POST /api/modelli/calibra (SSE) ─────

BASE = "http://127.0.0.1:7870"          # il server accetta solo un Host locale
MODELLI_FINTI = ["alfa9:7b", "beta9:7b"]
DIGEST_FINTI = {"alfa9:7b": "sha256:alfa", "beta9:7b": "sha256:beta"}


def _motore_finto():
    m = Motore("ollama", "Ollama", "http://127.0.0.1:11434", list(MODELLI_FINTI),
               {n: int(4 * GIB) for n in MODELLI_FINTI})
    m.digests = dict(DIGEST_FINTI)
    return m


def _app(tmp_path, calibra=None, scopri=None):
    return crea_app(tmp_path / "dati", scopri_motori=scopri or (lambda: [_motore_finto()]), docker=False,
                    rileva_hardware=_hw_t3, info=lambda m, n: {}, rileva_kv=lambda: {"tipo": "f16"},
                    in_memoria=lambda m: {"gestibile": True, "raggiungibile": True, "modelli": []},
                    **({"calibra": calibra} if calibra else {}))


def _dati(tmp_path):
    """La cartella dati vera dell'app creata da `_app` (crea_app la usa come radice)."""
    return tmp_path / "dati"


@pytest.mark.usefixtures("pacchetti_attivi")
def test_get_calibrazione_elenca_installati_calibrati_stantii_e_nuovi(tmp_path):
    dati = _dati(tmp_path)
    dati.mkdir(parents=True, exist_ok=True)
    C.scrivi_voce(dati, "alfa9:7b", {"json": 100, "codice": 75, "fedelta": 90}, digest="sha256:alfa")
    C.registra_velocita(dati, "alfa9:7b", 440, 10_000_000_000)          # 44 tok/s
    with TestClient(_app(tmp_path), base_url=BASE) as client:
        r = client.get("/api/modelli/calibrazione", headers={"X-Verice": "1"})
    assert r.status_code == 200
    d = r.json()
    voci = {v["nome"]: v for v in d["modelli"]}
    assert set(voci) == set(MODELLI_FINTI)
    assert voci["alfa9:7b"]["stato"] == "calibrato" and voci["alfa9:7b"]["tok_s"] == pytest.approx(44.0)
    assert voci["alfa9:7b"]["json"] == 100 and voci["alfa9:7b"]["codice"] == 75
    assert voci["alfa9:7b"]["punteggi"]["codice"] is not None
    assert voci["beta9:7b"]["stato"] == "non_calibrato" and voci["beta9:7b"]["json"] is None
    assert d["soglia_lento"] == C.VELOCITA_LENTA and d["gestibile"] is True


def test_get_calibrazione_marca_stantio_quando_il_digest_e_cambiato(tmp_path):
    dati = _dati(tmp_path)
    dati.mkdir(parents=True, exist_ok=True)
    C.scrivi_voce(dati, "alfa9:7b", {"json": 50, "codice": 50, "fedelta": 50}, digest="sha256:riscaricato")
    with TestClient(_app(tmp_path), base_url=BASE) as client:
        d = client.get("/api/modelli/calibrazione", headers={"X-Verice": "1"}).json()
    voci = {v["nome"]: v for v in d["modelli"]}
    assert voci["alfa9:7b"]["stato"] == "stantio"


def test_get_calibrazione_segnala_i_modelli_lenti(tmp_path):
    dati = _dati(tmp_path)
    dati.mkdir(parents=True, exist_ok=True)
    C.scrivi_voce(dati, "alfa9:7b", {"json": 50, "codice": 50, "fedelta": 50}, digest="sha256:alfa")
    C.registra_velocita(dati, "alfa9:7b", 30, 10_000_000_000)           # 3 tok/s
    with TestClient(_app(tmp_path), base_url=BASE) as client:
        d = client.get("/api/modelli/calibrazione", headers={"X-Verice": "1"}).json()
    voci = {v["nome"]: v for v in d["modelli"]}
    assert voci["alfa9:7b"]["lento"] is True and voci["beta9:7b"]["lento"] is False


def test_api_calibrazione_vuole_l_header_dell_app(tmp_path):
    with TestClient(_app(tmp_path), base_url=BASE) as client:
        assert client.get("/api/modelli/calibrazione").status_code == 403
        assert client.post("/api/modelli/calibra", json={}).status_code == 403


def _eventi_sse(testo: str) -> list[dict]:
    return [json.loads(p[5:]) for p in testo.split("\n\n") if p.strip().startswith("data:")]


def test_post_calibra_un_solo_modello_in_sse(tmp_path):
    chiamate = []

    def calibra(motore, modelli, cartella, *, annulla=None, digests=None, **kw):
        chiamate.append({"modelli": list(modelli), "digests": dict(digests or {}), "url": motore.url})
        yield {"tipo": "progresso", "modello": modelli[0], "prova": "json", "fatte": 0, "totale": 4,
               "testo": "prova JSON…"}
        yield {"tipo": "risultato", "modello": modelli[0], "voce": {"nome": modelli[0], "json": 100}}
        yield {"tipo": "fine", "calibrati": list(modelli), "annullato": False}

    with TestClient(_app(tmp_path, calibra=calibra), base_url=BASE) as client:
        r = client.post("/api/modelli/calibra", json={"modello": "beta9:7b"}, headers={"X-Verice": "1"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    eventi = _eventi_sse(r.text)
    assert [e["tipo"] for e in eventi] == ["progresso", "risultato", "fine"]
    assert chiamate == [{"modelli": ["beta9:7b"], "digests": DIGEST_FINTI, "url": "http://127.0.0.1:11434"}]


def test_post_calibra_senza_modello_fa_solo_i_non_calibrati(tmp_path):
    dati = _dati(tmp_path)
    dati.mkdir(parents=True, exist_ok=True)
    C.scrivi_voce(dati, "alfa9:7b", {"json": 100, "codice": 100, "fedelta": 100}, digest="sha256:alfa")
    chiamate = []

    def calibra(motore, modelli, cartella, *, annulla=None, digests=None, **kw):
        chiamate.append(list(modelli))
        yield {"tipo": "fine", "calibrati": list(modelli), "annullato": False}

    with TestClient(_app(tmp_path, calibra=calibra), base_url=BASE) as client:
        r = client.post("/api/modelli/calibra", json={}, headers={"X-Verice": "1"})
    assert r.status_code == 200
    assert chiamate == [["beta9:7b"]]          # alfa è già calibrato e col digest giusto


def test_post_calibra_rifa_anche_gli_stantii(tmp_path):
    dati = _dati(tmp_path)
    dati.mkdir(parents=True, exist_ok=True)
    C.scrivi_voce(dati, "alfa9:7b", {"json": 100, "codice": 100, "fedelta": 100}, digest="sha256:altro")
    chiamate = []

    def calibra(motore, modelli, cartella, *, annulla=None, digests=None, **kw):
        chiamate.append(list(modelli))
        yield {"tipo": "fine", "calibrati": list(modelli), "annullato": False}

    with TestClient(_app(tmp_path, calibra=calibra), base_url=BASE) as client:
        client.post("/api/modelli/calibra", json={}, headers={"X-Verice": "1"})
    assert chiamate == [["alfa9:7b", "beta9:7b"]]


def test_post_calibra_senza_niente_da_fare_lo_dice_e_non_chiama_il_modello(tmp_path):
    dati = _dati(tmp_path)
    dati.mkdir(parents=True, exist_ok=True)
    for nome in MODELLI_FINTI:
        C.scrivi_voce(dati, nome, {"json": 10, "codice": 10, "fedelta": 10}, digest=DIGEST_FINTI[nome])

    def calibra(*a, **k):
        pytest.fail("non doveva calibrare niente")
        yield

    with TestClient(_app(tmp_path, calibra=calibra), base_url=BASE) as client:
        r = client.post("/api/modelli/calibra", json={}, headers={"X-Verice": "1"})
    eventi = _eventi_sse(r.text)
    assert [e["tipo"] for e in eventi] == ["fine"] and eventi[0]["calibrati"] == []


def test_post_calibra_rifiuta_un_modello_non_installato(tmp_path):
    with TestClient(_app(tmp_path), base_url=BASE) as client:
        r = client.post("/api/modelli/calibra", json={"modello": "mai-visto:1b"}, headers={"X-Verice": "1"})
    assert r.status_code == 404 and "install" in r.json()["detail"].lower()


def test_post_calibra_rifiuta_un_nome_non_valido(tmp_path):
    with TestClient(_app(tmp_path), base_url=BASE) as client:
        r = client.post("/api/modelli/calibra", json={"modello": "../../etc/passwd"},
                        headers={"X-Verice": "1"})
    assert r.status_code in (400, 404)


def test_post_calibra_senza_server_di_modelli(tmp_path):
    with TestClient(_app(tmp_path, scopri=lambda: []), base_url=BASE) as client:
        r = client.post("/api/modelli/calibra", json={}, headers={"X-Verice": "1"})
        assert r.status_code == 409
        d = client.get("/api/modelli/calibrazione", headers={"X-Verice": "1"}).json()
    assert d["modelli"] == [] and d["gestibile"] is False


def test_errore_dentro_la_calibrazione_arriva_come_evento(tmp_path):
    def calibra(motore, modelli, cartella, *, annulla=None, digests=None, **kw):
        raise RuntimeError("Ollama è sparito")
        yield

    with TestClient(_app(tmp_path, calibra=calibra), base_url=BASE) as client:
        r = client.post("/api/modelli/calibra", json={"modello": "alfa9:7b"}, headers={"X-Verice": "1"})
    eventi = _eventi_sse(r.text)
    assert eventi[-1]["tipo"] == "errore" and "Ollama è sparito" in eventi[-1]["testo"]


def test_una_calibrazione_alla_volta(tmp_path):
    partita, libera = threading.Event(), threading.Event()

    def calibra(motore, modelli, cartella, *, annulla=None, digests=None, **kw):
        partita.set()
        libera.wait(10)
        yield {"tipo": "fine", "calibrati": [], "annullato": False}

    app = _app(tmp_path, calibra=calibra)
    with TestClient(app, base_url=BASE) as client:
        esiti = []

        def prima():
            esiti.append(client.post("/api/modelli/calibra", json={"modello": "alfa9:7b"},
                                     headers={"X-Verice": "1"}).status_code)
        t = threading.Thread(target=prima, daemon=True)
        t.start()
        assert partita.wait(10), "la prima calibrazione non è partita"
        seconda = client.post("/api/modelli/calibra", json={"modello": "beta9:7b"}, headers={"X-Verice": "1"})
        assert seconda.status_code == 409 and "corso" in seconda.json()["detail"]
        libera.set()
        t.join(10)
    assert esiti == [200]


@pytest.mark.usefixtures("pacchetti_attivi")
def test_il_routing_del_server_usa_la_calibrazione_su_disco(tmp_path):
    """`/api/hardware` instrada con la calibrazione letta dalla cartella dati."""
    dati = _dati(tmp_path)
    dati.mkdir(parents=True, exist_ok=True)
    with TestClient(_app(tmp_path), base_url=BASE) as client:
        prima = client.get("/api/hardware", headers={"X-Verice": "1"}).json()
        assert _per_compito(prima, "codice")["modello"] == "alfa9:7b"
        assert _per_compito(prima, "codice")["calibrato"] is False
        C.scrivi_voce(dati, "beta9:7b", {"json": 95, "codice": 100, "fedelta": 95}, digest="sha256:beta")
        C.registra_velocita(dati, "beta9:7b", 440, 10_000_000_000)
        dopo = client.get("/api/hardware", headers={"X-Verice": "1"}).json()
    c = _per_compito(dopo, "codice")
    assert c["modello"] == "beta9:7b" and c["calibrato"] is True
    assert "calibrato:" in c["spiegazione"] and "44 tok/s" in c["spiegazione"]


# ── la prova di codice c'è solo col pacchetto Sviluppo acceso ────────────────

SENZA_CODICE = ("chat", "rapporto", "sicurezza_report")          # compiti che la prova di codice non tocca


@pytest.mark.parametrize("codice", [None, 0, 25, 100])
@pytest.mark.parametrize("acceso", [True, False])
def test_chat_rapporto_e_report_non_cambiano_di_un_punto(codice, acceso):
    """Gli stessi numeri di prima dei pacchetti, scritti a mano: né il voto di codice né l'interruttore contano."""
    attesi = {"chat": 0.65 * 72 + 0.20 * 81 + 0.15 * 50, "rapporto": 0.50 * 72 + 0.40 * 81 + 0.10 * 50,
              "sicurezza_report": 0.65 * 72 + 0.20 * 81 + 0.15 * 50}              # 20 tok/s = 50 punti di velocità
    v = _voce(json_=81, codice=codice, fedelta=72, tok_s=20.0) | {"versione_prove": C.VERSIONE_PROVE}
    for compito in SENZA_CODICE:
        assert C.punteggio_compito(v, compito, con_codice=acceso) == pytest.approx(attesi[compito])
        assert C.punteggi_per_compito(v, con_codice=acceso)[compito] == pytest.approx(attesi[compito])
    assert C.punteggio_compito(v, "chat", 30.0, con_codice=acceso) == pytest.approx(0.75 * attesi["chat"] + 0.25 * 30)
    assert C.punteggio_compito(v, "chat", velocita=False, con_codice=acceso) == pytest.approx((0.65 * 72 + 0.20 * 81) / 0.85)


def test_chat_e_rapporto_scelgono_lo_stesso_modello_con_e_senza_codice():
    hw, modelli = _hw_t3(), [_modello("alfa9:7b"), _modello("beta9:7b"), _modello("gemma4:e4b"), _modello("gemma4:12b", 7.6)]
    casi = [((40, 60, 40, 30.0), (95, 60, 90, 30.0)), ((95, 60, 95, 30.0), (20, 60, 15, 30.0)),
            ((80, 60, 80, 70.0), (80, 60, 80, 5.0)), ((99, 0, 99, 30.0), (98, 100, 98, 30.0))]
    for alfa, beta in casi:
        for installati in (modelli[:2], modelli):
            completi = _cal(alfa9__7b=alfa, beta9__7b=beta, gemma4__e4b=beta, gemma4__12b=alfa)
            monchi = {n: v | {"codice": None} for n, v in completi.items()}
            misti = completi | {"beta9:7b": monchi["beta9:7b"], "gemma4:12b": monchi["gemma4:12b"]}
            for compito in SENZA_CODICE:
                viste = [_per_compito(hardware.consiglia(hw, installati, calibrazione=c, con_codice=a), compito)
                         for c in (completi, monchi, misti) for a in (True, False)]
                assert len({(x["modello"], x["calibrazione"]["punteggio"] if x["calibrazione"] else None)
                            for x in viste}) == 1, (compito, alfa, beta)


def test_sviluppo_spento_toglie_il_codice_a_tutti_e_riporta_i_pesi_a_uno():
    """Con lo stesso JSON e la stessa fedeltà il voto è lo stesso, che il modello abbia o no un voto di codice."""
    con, senza = _voce(json_=80, codice=0, fedelta=40), _voce(json_=80, codice=None, fedelta=40)
    atteso = (0.60 * 80 + 0.25 * 40) / 0.85
    for v in (con, senza):
        assert C.punteggio_compito(v, "sicurezza_analisi", con_codice=False) == pytest.approx(atteso)
        assert C.punteggio_compito(v, "codice", con_codice=False) is None
    assert sum(C.pesi_di("sicurezza_analisi", False).values()) == pytest.approx(1.0)
    assert C.PESI["sicurezza_analisi"] == {"json": 0.60, "fedelta": 0.25, "codice": 0.15}     # non si toccano


def test_sviluppo_acceso_senza_prova_di_codice_non_da_un_voto():
    v = _voce(json_=100, codice=None, fedelta=100, tok_s=40.0)
    for kw in ({}, {"velocita": False}, {"lungo": 90.0}):
        assert C.punteggio_compito(v, "codice", **kw) is None
        assert C.punteggio_compito(v, "sicurezza_analisi", **kw) is None
        assert C.punteggio_compito(v, "chat", **kw) is not None
    assert C.punteggio_compito(_voce(json_=100, codice=0, fedelta=100), "sicurezza_analisi") == pytest.approx(85.0)


@pytest.mark.parametrize("compito", ["codice", "sicurezza_analisi"])
def test_un_voto_mancante_non_rompe_il_confronto_e_non_passa_davanti(compito):
    """Chi non ha la prova di codice vale come mai provato: non supera chi l'ha superata, e se è la scelta di
    catalogo resta al suo posto senza essere spacciato per calibrato."""
    hw, modelli = _hw_t3(), [_modello("alfa9:7b"), _modello("beta9:7b")]
    lunga = {"digest": "", "versione": C.VERSIONE_PROVE_LUNGHE,
             "prove": {p: {"punteggio": 99.0} for p in C.PROVE_LUNGHE}}
    assert set(C.prove_lunghe_di({"prove_lunghe": lunga})) == set(C.PROVE_LUNGHE)
    for in_piu in ({}, {"prove_lunghe": lunga}):
        cal = _cal(alfa9__7b=(100, None, 100, 90.0), beta9__7b=(90, 90, 90, 30.0))
        cal["alfa9:7b"] |= in_piu
        c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), compito)
        assert c["modello"] == "beta9:7b" and c["calibrato"] is True
        cal["beta9:7b"] |= {"json": 10, "codice": 10, "fedelta": 10}                # provato, e andato male
        c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), compito)
        assert c["modello"] == "alfa9:7b" and c["calibrato"] is False and c["calibrazione"] is None
        assert "calibrato:" not in c["spiegazione"]
        nessuno = {n: v | {"codice": None} for n, v in cal.items()}
        assert _per_compito(hardware.consiglia(hw, modelli, calibrazione=nessuno), compito)["modello"] == "alfa9:7b"


@pytest.mark.parametrize("codice_alfa,codice_beta", [(None, None), (None, 0), (0, None), (100, None), (None, 100)])
def test_sviluppo_spento_confronta_chi_ha_la_prova_lunga_e_chi_no_senza_il_codice(codice_alfa, codice_beta):
    """Fra uno con la prova lunga e uno senza contano le sole micro-prove (il secondo punto in cui si calcola il
    voto): anche lì il codice resta fuori per tutti e due, e un voto di codice mancante non rompe il confronto."""
    hw, modelli = _hw_t3(), [_modello("alfa9:7b"), _modello("beta9:7b")]
    cal = _cal(alfa9__7b=(60, codice_alfa, 60, 30.0), beta9__7b=(70, codice_beta, 70, 30.0))
    cal["alfa9:7b"]["prove_lunghe"] = {"digest": "", "versione": C.VERSIONE_PROVE_LUNGHE,
                                       "prove": {"documento_16k": {"punteggio": 99.0}}}
    c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal, con_codice=False), "sicurezza_analisi")
    assert c["modello"] == "beta9:7b" and c["calibrazione"]["punteggio"] == 70.0


def test_un_modello_del_catalogo_senza_codice_non_lo_scavalca_uno_provato():
    """La scelta di catalogo resta: una prova mancante non è una prova andata male."""
    hw, modelli = _hw_t3(), [_modello("gemma4:e4b"), _modello("gemma4:12b", 7.6)]
    prima = _per_compito(hardware.consiglia(hw, modelli), "sicurezza_analisi")["modello"]
    altro = next(m["nome"] for m in modelli if m["nome"] != prima)
    cal = {prima: _cal(x=(50, None, 50, 30.0))["x"], altro: _cal(x=(100, 100, 100, 30.0))["x"]}
    assert _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal), "sicurezza_analisi")["modello"] == prima
    # Con Sviluppo spento il codice non conta per nessuno dei due: si confrontano, e vince chi è andato meglio.
    c = _per_compito(hardware.consiglia(hw, modelli, calibrazione=cal, con_codice=False), "sicurezza_analisi")
    assert c["modello"] == altro and "codice" not in c["calibrazione"]["testo"]


def test_stato_incompleto_solo_con_sviluppo_acceso():
    v = _voce(json_=100, codice=None, fedelta=100) | {"versione_prove": C.VERSIONE_PROVE, "digest": "d"}
    assert C.stato_voce(v, "d", con_codice=False) == "calibrato"
    assert C.stato_voce(v, "d") == "incompleto"
    assert C.stato_voce(v | {"codice": 0}, "d") == "calibrato"         # zero è un voto, non una prova mancante
    assert C.stato_voce(v, "altro") == "stantio" and C.stato_voce(v, "altro", con_codice=False) == "stantio"


def test_senza_codice_la_prova_non_si_chiede_e_niente_si_esegue(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "valuta_codice", lambda *a, **k: pytest.fail("codice del modello eseguito"))
    registro = []
    motore = Motore("ollama", "Ollama", "http://127.0.0.1:11434")
    eventi = list(C.calibra(motore, ["m:1"], tmp_path, digests={"m:1": "d"}, con_codice=False,
                            chat=chat_finta(_risposte_perfette(), registro), scarica=lambda *a, **k: {"ok": True}))
    assert [r["prova"] for r in registro] == ["json", "fedelta_1", "fedelta_2"]
    assert {e["totale"] for e in eventi if e["tipo"] == "progresso"} == {3}
    voce = next(e["voce"] for e in eventi if e["tipo"] == "risultato")
    assert voce["stato"] == "calibrato" and voce["codice"] is None and voce["punteggi"]["codice"] is None
    assert voce["punteggi"]["sicurezza_analisi"] == pytest.approx(100.0)


def test_rifare_le_prove_senza_codice_tiene_il_voto_solo_se_vale_ancora(tmp_path):
    nuovi = {"json": 90, "fedelta": 90}
    for nome, digest, atteso in (("stesso:1", "d1", 75), ("riscaricato:1", "d2", None)):
        C.scrivi_voce(tmp_path, nome, {"json": 10, "codice": 75, "codice_dettaglio": "x", "fedelta": 10}, digest="d1")
        assert C.scrivi_voce(tmp_path, nome, nuovi, digest=digest)["codice"] == atteso
        assert C.stato_voce(C.voce(tmp_path, nome), digest) == ("calibrato" if atteso else "incompleto")
    dati = C.leggi(tmp_path)
    dati["modelli"]["stesso:1"]["versione_prove"] = C.VERSIONE_PROVE - 1        # altre prove, stessi pesi
    C._scrivi(tmp_path, dati)
    assert C.scrivi_voce(tmp_path, "stesso:1", nuovi, digest="d1")["codice"] is None


def test_accendere_sviluppo_chiede_la_prova_di_codice(tmp_path):
    """Il giro intero sul server: spento non si chiede e il modello è a posto; acceso si torna a chiedere."""
    chieste = []

    def calibra(motore, modelli, cartella, *, digests=None, con_codice=True, **kw):
        chieste.append((list(modelli), con_codice))
        for m in modelli:
            C.scrivi_voce(cartella, m, {"json": 100, "fedelta": 100} | ({"codice": 100} if con_codice else {}),
                          digest=digests[m])
        yield {"tipo": "fine", "calibrati": list(modelli), "annullato": False}

    with TestClient(_app(tmp_path, calibra=calibra), base_url=BASE, headers={"X-Verice": "1"}) as client:
        def stato():
            d = client.get("/api/modelli/calibrazione").json()
            return d["prove"], {v["stato"] for v in d["modelli"]}

        def sviluppo(acceso):
            assert client.patch("/api/impostazioni", json={"pacchetto_sviluppo_attivo": acceso}).status_code == 200

        client.post("/api/modelli/calibra", json={})
        assert stato() == (["json", "fedelta"], {"calibrato"})
        assert "già calibrati" in client.post("/api/modelli/calibra", json={}).text
        sviluppo(True)
        assert stato() == (["json", "codice", "fedelta"], {"incompleto"})
        client.post("/api/modelli/calibra", json={})
        assert stato()[1] == {"calibrato"}
        sviluppo(False)
        assert stato() == (["json", "fedelta"], {"calibrato"})
    assert [c for _, c in chieste] == [False, True] and all(set(m) == set(MODELLI_FINTI) for m, _ in chieste)


@pytest.mark.parametrize("acceso", [True, False])
def test_cli_segue_il_pacchetto_sviluppo(tmp_path, monkeypatch, capsys, acceso):
    from verice.impostazioni import Impostazioni
    Impostazioni(tmp_path).aggiorna({"pacchetto_sviluppo_attivo": acceso})
    registro = []
    motore = Motore("ollama", "Ollama", "http://127.0.0.1:11434", ["a:1"])
    monkeypatch.setattr("verice.motori.scopri", lambda *a, **k: [motore])
    monkeypatch.setattr("verice.motori.chat_completa", chat_finta(_risposte_perfette(), registro))
    monkeypatch.setattr("verice.motori.scarica_modello", lambda m, n, **k: {"ok": True})
    assert C.main(["--dati", str(tmp_path)]) == 0
    fuori = capsys.readouterr().out
    assert ("codice" in [r["prova"] for r in registro]) is acceso
    assert ("pacchetto Sviluppo è spento" in fuori) is not acceso and "incompleto" not in fuori


def test_digest_dei_modelli_letto_da_api_tags(tmp_path):
    """Il digest arriva da /api/tags e finisce nei metadati come «verice.digest»."""
    import httpx

    from verice import motori

    voci = {"models": [{"name": "alfa9:7b", "size": 4_000_000_000, "digest": "sha256:alfa"},
                       {"name": "beta9:7b", "size": 4_000_000_000}]}
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=voci)))
    trovati = motori.scopri(client=client)
    ollama = next(m for m in trovati if m.tipo == "ollama")
    assert ollama.digests == {"alfa9:7b": "sha256:alfa"}
    assert hardware.digest_installato({"nome": "alfa9:7b", "info": {"verice.digest": "sha256:alfa"}}) == "sha256:alfa"
    assert hardware.digest_installato({"nome": "x", "info": {}}) == ""


def test_la_telemetria_dello_scheletro_punta_alla_cartella_dati(tmp_path):
    from verice import motori

    with TestClient(_app(tmp_path), base_url=BASE) as client:
        client.get("/api/stato", headers={"X-Verice": "1"})
        assert motori.CARTELLA_TELEMETRIA == _dati(tmp_path)
