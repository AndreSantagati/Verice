"""Banco di riferimento (scripts/banco_riferimento.py): tutto con un motore finto, senza Ollama né GPU."""
import ast
import json
import re
import sys
from pathlib import Path

import httpx
import pytest

RADICE = Path(__file__).resolve().parents[1]
if str(RADICE / "scripts") not in sys.path:
    sys.path.insert(0, str(RADICE / "scripts"))

import banco_riferimento as B  # noqa: E402
from verice import prova_avvio, prove_lunghe as P  # noqa: E402
from verice.motori import Motore  # noqa: E402

URL = "http://127.0.0.1:11434"
HW = {"sistema": "Windows", "versione_sistema": "11", "architettura": "AMD64", "cpu": "CPU di prova", "thread": 16,
      "ram_gib": 64.0, "memoria_unificata": False, "gpu": [{"nome": "GPU di prova", "vram_gib": 16.0}]}
LLAMA = (rf'"C:\Users\<utente>\AppData\Local\Programs\Ollama\lib\ollama\llama-server.exe" --model '
         rf"C:\Users\<utente>\.ollama\models\blobs\sha256-{'a1b2c3d4e5f6' * 5}aaaa --port 57861 --host 127.0.0.1 --no-webui "
         "-c {c} -np 1 --cache-type-k q8_0 --flash-attn on -ub 1024")


def motore(*nomi, **campi):
    nomi = nomi or ("piccolo:4b",)
    return Motore("ollama", "Ollama", URL, list(nomi), dimensioni={n: (i + 1) * 10 ** 9 for i, n in enumerate(nomi)},
                  digests={n: f"{i}" * 64 for i, n in enumerate(nomi)}, versione="0.40.24", **campi)


class Ollama:
    """Ollama finto: risponde bene a tutte le prove. `ricariche`: numeri di chiamata (da 1) in cui il modello risulta
    ricaricato; `intrusi`: numeri di chiamata dopo cui in memoria c'è anche un altro modello."""

    def __init__(self, ricariche=(), intrusi=(), errore=None, sbaglia=()):
        self.ricariche, self.intrusi, self.errore, self.sbaglia = set(ricariche), set(intrusi), errore, set(sbaglia)
        self.n, self.finestra, self.caricato, self.scarichi, self.testi = 0, None, None, 0, []

    def chat(self, motore, modello, messaggi, *, finestra, tools=None, schema_json=None, **kw):
        self.n += 1
        if self.errore:
            raise self.errore
        fresco, self.finestra, self.caricato = self.finestra != finestra, finestra, modello
        fine = {"motivo": "stop", "token_letti": 3000, "token_generati": 128, "lettura_tok_s": 4000.0, "tok_s": 80.0,
                "caricamento_ms": 5000.0 if fresco or self.n in self.ricariche else 4.0, "durata_ms": 100.0, "tool_calls": []}
        if schema_json:
            return json.dumps({"porta": 8443, "cifrato": True, "gravita": "bassa"}), fine
        if tools == [prova_avvio.STRUMENTO]:
            return "", {**fine, "tool_calls": [{"name": prova_avvio.NOME_STRUMENTO, "arguments": prova_avvio.ARGOMENTI_ATTESI}]}
        if tools:
            return "ESITO: NON FATTO", fine
        for prova in ("documento_16k", "documento_32k"):
            for v in P.VARIANTI:
                if messaggi == P.messaggi_documento(prova, v):
                    self.testi.append((prova, v))
                    giuste = [P.NON_INDICATO if d["atteso"] is None else d["atteso"] for d in P.documento(prova, v)["domande"]]
                    if v in self.sbaglia:
                        giuste[0] = 999
                    return "\n".join(f"{i}: {g}" for i, g in enumerate(giuste, 1)), {**fine, "token_letti": finestra * 3 // 4}
        return "riassunto", fine

    def in_memoria(self, motore, client=None):
        voci = [self.caricato] if self.caricato else []
        if self.n in self.intrusi:
            voci.append("altro:7b")
        return {"gestibile": True, "raggiungibile": True, "modelli": [
            {"nome": v, "size_gib": 4.0, "size_vram_gib": 4.0, "finestra": self.finestra} for v in voci]}

    def scarica(self, motore, modello):
        self.caricato = self.finestra = None
        self.scarichi += 1

    def sonde(self):
        return {"chat": self.chat, "in_memoria": self.in_memoria, "scarica": self.scarica,
                "processi": lambda: [LLAMA.replace("{c}", str(self.finestra))]}


VOCE = {"nome": "piccolo:4b", "finestre": [32768, 16384, 8192], "dove": "gpu"}


def lancia(tmp_path, o, m=None, voci=None, oggi="2026-12-21", saltati=(), esecuzioni=3, hw=None):
    m = m or motore()
    dati = B.apri(tmp_path, "banco-prova", oggi, B.hardware_pubblico(hw or HW), esecuzioni)
    B.misura(m, voci or [VOCE], list(saltati), dati, tmp_path,
             esegui=lambda mo, v, n: B.esegui_variante(mo, v, n, attendi=lambda _m: None, **o.sonde()))
    return json.loads((tmp_path / f"{dati['data']}_banco-prova.json").read_text(encoding="utf-8")), \
        (tmp_path / f"{dati['data']}_banco-prova.md").read_text(encoding="utf-8")


def test_sintassi_python_311():
    percorso = RADICE / "scripts" / "banco_riferimento.py"
    ast.parse(percorso.read_text(encoding="utf-8"), filename=str(percorso), feature_version=(3, 11))


# ---------- la misura ----------

def test_tre_esecuzioni_su_tre_varianti_con_risposte_e_flag(tmp_path):
    o = Ollama(sbaglia={2})
    dati, md = lancia(tmp_path, o, saltati=[("enorme:400b", "per la stima non entra in memoria")])
    esecuzioni = dati["modelli"]["piccolo:4b"]["esecuzioni"]
    assert [e["variante"] for e in esecuzioni] == [1, 2, 3] and dati["completo"]
    assert sorted(o.testi) == sorted((p, v) for p in ("documento_16k", "documento_32k") for v in P.VARIANTI)
    assert o.scarichi == 3                                      # ogni esecuzione riparte a memoria vuota
    e = esecuzioni[0]
    assert e["avvio"]["esito"] == "funziona" and e["avvio"]["json"] and e["avvio"]["strumenti"] == "ok"
    assert [e["lunghe"][p]["punteggio"] for p in P.FINESTRE] == [100, 0, 100]
    assert e["motore"] == "Ollama 0.40.24" and e["impronta_pesi"] == "0" * 12 and not e["disturbi"]
    assert {c["prova"] for c in e["chiamate"]} == {"avvio", *P.FINESTRE} and all("testo" in c for c in e["chiamate"])
    assert "--flash-attn on" in e["flag"]["16384"] and "-c 32768" in e["flag"]["32768"]
    assert "| `piccolo:4b` | funziona | 100 (87,5-100) | 100 (87,5-100) | 0 | 4000 | 80 | 5 |" in md
    assert "`enorme:400b`: saltato, per la stima non entra in memoria" in md and "Misura non finita" not in md


def test_si_riprende_da_dove_era_e_non_si_rifa_niente(tmp_path):
    o = Ollama()
    m = motore("piccolo:4b", "medio:9b")
    voci = [VOCE, {**VOCE, "nome": "medio:9b"}]
    veri, fatte = B.esegui_variante, []

    def si_ferma(mo, v, n):
        if len(fatte) == 4:
            raise KeyboardInterrupt
        fatte.append((v["nome"], n))
        return veri(mo, v, n, attendi=lambda _m: None, **o.sonde())

    dati = B.apri(tmp_path, "banco-prova", "2026-12-21", B.hardware_pubblico(HW), 3)
    with pytest.raises(KeyboardInterrupt):
        B.misura(m, voci, [], dati, tmp_path, esegui=si_ferma)
    assert "Misura non finita" in (tmp_path / "2026-12-21_banco-prova.md").read_text(encoding="utf-8")
    prima = o.n
    dati, _ = lancia(tmp_path, o, m, voci, oggi="2026-12-22")       # il giorno dopo: stesso file
    assert dati["data"] == "2026-12-21" and dati["completo"] and len(list(tmp_path.glob("*.json"))) == 1
    assert [len(x["esecuzioni"]) for x in dati["modelli"].values()] == [3, 3]
    assert o.n - prima == prima // 4 * 2                              # solo le due che mancavano
    lancia(tmp_path, o, m, voci, oggi="2026-12-23")                   # finita: una misura nuova, in un file nuovo
    assert len(list(tmp_path.glob("*.json"))) == 2 and not list(tmp_path.glob("*.tmp"))


def test_con_pesi_o_computer_diversi_non_si_mescola(tmp_path):
    o = Ollama()
    lancia(tmp_path, o)
    nuovi = motore()
    nuovi.digests["piccolo:4b"] = "f" * 64
    dati, _ = lancia(tmp_path, o, nuovi)
    assert {e["impronta_pesi"] for e in dati["modelli"]["piccolo:4b"]["esecuzioni"]} == {"f" * 12}
    with pytest.raises(B.Fermo, match="altra etichetta"):
        lancia(tmp_path, o, hw={**HW, "ram_gib": 32.0})


def test_un_modello_che_non_parte_non_fa_le_prove_lunghe(tmp_path):
    dati, md = lancia(tmp_path, Ollama(errore=RuntimeError("unknown model architecture")), esecuzioni=1)
    e = dati["modelli"]["piccolo:4b"]["esecuzioni"][0]
    assert e["avvio"]["esito"] == "non_parte" and "lunghe" not in e
    assert "| `piccolo:4b` | non parte | — |" in md


def test_se_ollama_si_chiude_ci_si_ferma_senza_registrare(tmp_path):
    with pytest.raises(B.Fermo, match="non risponde"):
        lancia(tmp_path, Ollama(errore=httpx.ConnectError("rifiutata")))
    assert not list(tmp_path.iterdir())


# ---------- disturbi ----------

@pytest.mark.parametrize("guasto", [{"ricariche": {3}}, {"intrusi": {6}}])
def test_un_esecuzione_disturbata_si_rifa(tmp_path, guasto):
    o = Ollama(**guasto)
    dati, md = lancia(tmp_path, o, esecuzioni=1)
    e = dati["modelli"]["piccolo:4b"]["esecuzioni"][0]
    assert e["rifatta_per"] and not e["disturbi"] and e["lunghe"]["documento_16k"]["punteggio"] == 100
    assert o.testi.count(("documento_32k", 1)) == 1                  # la prima si è fermata subito
    assert "rifatta, la prima volta un altro programma usava Ollama" in md


def test_se_il_disturbo_resta_i_voti_valgono_e_i_tempi_no(tmp_path):
    dati, md = lancia(tmp_path, Ollama(ricariche=range(1, 100)), esecuzioni=1)
    e = dati["modelli"]["piccolo:4b"]["esecuzioni"][0]
    assert e["disturbi"] and e["rifatta_per"]
    assert B.valore(e, "documento_16k", False) == 100 and B.valore(e, "tok_s", True) is None
    assert "Tempi non validi" in md and re.search(r"\| funziona \| 100 \| 100 \| 0 \| — \| — \| — \|", md)


def test_cambiare_finestra_ricarica_il_modello_e_non_e_un_disturbo(tmp_path):
    dati, _ = lancia(tmp_path, Ollama(), esecuzioni=1)
    e = dati["modelli"]["piccolo:4b"]["esecuzioni"][0]
    assert sum(c["caricamento_ms"] > B.RICARICA_MS for c in e["chiamate"]) == 3 and not e["disturbi"]


def test_si_aspetta_che_ollama_sia_libero_poi_ci_si_ferma():
    ora = [0.0]

    def dormi(s):
        ora[0] += s

    def stato(*sequenza):
        resto = list(sequenza)

        def leggi(_m):
            nome = resto.pop(0) if len(resto) > 1 else resto[0]
            return {"raggiungibile": nome != "spento", "modelli": [{"nome": nome}] if nome and nome != "spento" else []}
        return leggi

    # Un momento di memoria vuota fra due caricamenti non basta.
    B.attendi_libero(motore(), in_memoria=stato("x:1", "", "x:1", "", ""), dormi=dormi, orologio=lambda: ora[0])
    assert ora[0] == 4 * B.PAUSA_S
    with pytest.raises(B.Fermo, match="x:1.*ollama stop"):
        B.attendi_libero(motore(), in_memoria=stato("x:1"), dormi=dormi, orologio=lambda: ora[0])
    with pytest.raises(B.Fermo, match="non risponde"):
        B.attendi_libero(motore(), in_memoria=stato("spento"), dormi=dormi, orologio=lambda: ora[0])


# ---------- scelta dei modelli ----------

def test_dal_piu_piccolo_senza_quelli_che_non_servono():
    m = motore("grande:70b", "piccolo:4b", "embed:1", "piccolo:4b-t1")
    m.dimensioni = {"grande:70b": 400 * 2 ** 30, "piccolo:4b": 3 * 2 ** 30, "embed:1": 10 ** 8, "piccolo:4b-t1": 3 * 2 ** 30}
    info = lambda _m, n: {"verice.num_gpu": 0} if n.endswith("-t1") else \
        {"general.architecture": "bert"} if n.startswith("embed") else {}
    hw = {**HW, "ram_libera_gib": 50.0}
    scelti, saltati = B.scegli_modelli(m, hw, "q8_0", info=info)
    assert [v["nome"] for v in scelti] == ["piccolo:4b"] and scelti[0]["finestre"][0] == 32768
    assert dict(saltati).keys() == {"grande:70b", "embed:1", "piccolo:4b-t1"}
    assert [v["nome"] for v in B.scegli_modelli(m, hw, "q8_0", ["piccolo:4b-t1"], info)[0]] == ["piccolo:4b-t1"]
    with pytest.raises(B.Fermo, match="assente:1"):
        B.scegli_modelli(m, hw, "q8_0", ["assente:1"], info)


# ---------- numeri ----------

def _modello(*voti, chiave="documento_16k"):
    return B.riassunto([{"disturbi": [], "avvio": {}, "lunghe": {chiave: {"punteggio": v}}} for v in voti])


def test_una_differenza_conta_solo_se_gli_intervalli_non_si_toccano():
    r = {"a": _modello(80, 90, 85), "b": _modello(50, 60, 79), "c": _modello(70, 80, 75), "d": _modello(10, 10)}
    assert r["a"]["documento_16k"] == {"mediana": 85, "minimo": 80, "massimo": 90, "n": 3}
    # a e c si toccano a 80; d è più basso di tutti, ma ha due esecuzioni su tre.
    assert B.differenze_nette(r, "documento_16k", 3) == [("a", "b")]
    una = {"a": _modello(90), "b": _modello(10)}
    assert B.differenze_nette(una, "documento_16k", 1) == []          # una prova sola non basta mai
    assert B._cella(r["d"]["documento_16k"], 3) == "10 [2 su 3]" and B._cella(None, 3) == "—"


# ---------- dati personali ----------

def test_dai_flag_spariscono_percorsi_porte_e_indirizzi():
    flag = B.pulisci_flag(LLAMA.replace("{c}", "8192"))
    assert flag == ["--model sha256-a1b2c3d4e5f6", "--no-webui", "-c 8192", "-np 1", "--cache-type-k q8_0",
                    "--flash-attn on", "-ub 1024"]
    # macOS: ps non mette virgolette, nemmeno con uno spazio nel nome della cartella.
    mac = ("/Applications/Ollama.app/Contents/Resources/llama-server --model /Volumes/Disco Esterno/blobs/sha256-"
           + "0" * 64 + " --lora /Volumes/Disco Esterno/x.gguf --host=127.0.0.1 -ngl -1 -c 16384")
    assert B.pulisci_flag(mac) == ["--model sha256-" + "0" * 12, "--lora <percorso>", "-ngl -1", "-c 16384"]


def test_i_flag_sono_quelli_della_finestra_giusta_o_niente():
    a, b = LLAMA.replace("{c}", "8192"), LLAMA.replace("{c}", "32768")
    assert "-c 32768" in B.flag_per_finestra(32768, [a, b])
    assert B.flag_per_finestra(8192, [a, a]) is None and B.flag_per_finestra(16384, [a]) is None


def test_un_dato_personale_ferma_il_salvataggio(tmp_path):
    dati = B.apri(tmp_path, "banco-prova", "2026-12-21", B.hardware_pubblico(HW), 3)
    percorsi = ["/" + "Users/mario/x", "C:" + r"\Users\mario\x", "/" + "home/mario/x"]
    for p in percorsi:
        with pytest.raises(B.Fermo, match="percorso personale"):
            B.controlla_privato({**dati, "modelli": {"m": {"esecuzioni": [{"chiamate": [{"testo": p}]}]}}}, [])
    with pytest.raises(B.Fermo, match="etichetta"):
        B.controlla_privato({**dati, "macchina": "pc-mario"}, ["Mario"])
    # Una parola comune nella risposta di un modello non è una fuga di dati.
    B.controlla_privato({**dati, "modelli": {"m": {"esecuzioni": [{"chiamate": [{"testo": "dati"}]}]}}}, ["dati"])


@pytest.mark.parametrize("etichetta", [None, "Il Mio PC", "pc_mario", "9", "a" * 41])
def test_l_etichetta_della_macchina_e_obbligatoria_e_semplice(etichetta, capsys):
    with pytest.raises(SystemExit):
        B.main(["--macchina", etichetta] if etichetta else [])
    assert "etichetta" in capsys.readouterr().err


def test_elenco_non_esegue_niente_e_non_scrive_nella_calibrazione(tmp_path, monkeypatch, capsys):
    m = motore()
    monkeypatch.setattr(B.motori, "scopri", lambda: [m])
    monkeypatch.setattr(B.motori, "info_modello", lambda *_a: {})
    monkeypatch.setattr(B.hardware, "rileva", lambda: {**HW, "ram_libera_gib": 50.0})
    monkeypatch.setattr(B, "misura", lambda *a, **k: pytest.fail("ha eseguito"))
    monkeypatch.setattr(B, "scegli_modelli", lambda *a: ([VOCE], [("x:1", "non genera testo")]))
    assert B.main(["--elenco", "--uscita", str(tmp_path)]) == 0
    assert "piccolo:4b" in capsys.readouterr().out and not list(tmp_path.iterdir())
    monkeypatch.setattr(B.motori, "scopri", lambda: [])
    assert B.main(["--elenco"]) == 2 and "Ollama non risponde" in capsys.readouterr().err


def test_la_calibrazione_dell_utente_non_si_tocca(tmp_path, monkeypatch):
    for nome in ("salva_prova_avvio", "salva_prova_lunga", "registra_velocita", "segna_attesa"):
        monkeypatch.setattr(B.calibrazione, nome, lambda *a, **k: pytest.fail("ha scritto nella calibrazione"))
    lancia(tmp_path, Ollama(), esecuzioni=1)


def test_i_file_pubblicati_dicono_la_stessa_cosa():
    """Ogni coppia in docs/misure/riferimento: il riassunto è quello che si ricava dai dati grezzi."""
    for p in sorted((RADICE / "docs" / "misure" / "riferimento").glob("*.json")):
        dati = json.loads(p.read_text(encoding="utf-8"))
        assert p.name == f"{dati['data']}_{dati['macchina']}.json"
        assert p.with_suffix(".md").read_text(encoding="utf-8") == B.markdown(dati)
