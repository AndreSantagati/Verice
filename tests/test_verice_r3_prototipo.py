"""Test offline per Verice R3: Torneo parallelo + Fail-Before-Fix + RSA (codice) e nucleo neuro-simbolico (GRC)."""
import json

from verice.motori import Motore
from verice.vestiti.codice import codice as C
from verice.vestiti.codice import r3_torneo as R3C
from verice.vestiti.grc import r3_neurosimbolico as R3G

MOTORE_TEST = Motore("openai", "llama.cpp", "http://127.0.0.1:8080", ["qwen3.5:4b"])
HW_T3 = {"ram_gib": 64.0, "memoria_unificata": False,
         "gpu": [{"nome": "NVIDIA GeForce RTX 5080", "vram_gib": 15.92}]}
HW_CPU = {"ram_gib": 16.0, "memoria_unificata": False, "gpu": []}


def _blocco_codice(sol: str, tst: str) -> str:
    return f"```python file=soluzione.py\n{sol}\n```\n\n```python file=test_soluzione.py\n{tst}\n```"


# ========================= 1. Codice R3: Torneo Parallelo + RSA =========================

def test_torneo_sintesi_fast_path_evita_chiamate_extra():
    richiesta = (
        "Scrivi `raddoppia(n)`.\n"
        ">>> raddoppia(2)\n4\n"
        ">>> raddoppia(-3)\n-6\n"
    )
    chiamate = []

    def finta_chat(motore, modello, messaggi, **kw):
        chiamate.append(kw.get("temperatura"))
        return _blocco_codice(
            "def raddoppia(n):\n    return n * 2\n",
            "import unittest\nfrom soluzione import raddoppia\n"
            "class T(unittest.TestCase):\n    def test_ok(self): self.assertEqual(raddoppia(5), 10)\n",
        ), {"token_generati": 40}

    esito = R3C.torneo_sintesi(MOTORE_TEST, "qwen3.5:4b", richiesta, hw=HW_T3, chiama=finta_chat)
    assert esito["verificato"] is True
    assert esito["percorso"] == "fast_path"
    assert len(chiamate) == 1 and chiamate[0] == 0.0
    assert esito["telemetria"]["chiamate_llm"] == 1


def test_torneo_sintesi_parallelo_recupera_fallimento_greedy():
    richiesta = (
        "Scrivi `somma_positivi(xs)`.\n"
        ">>> somma_positivi([1, -2, 3])\n4\n"
        ">>> somma_positivi([-5, -1])\n0\n"
    )
    tst = (
        "import unittest\nfrom soluzione import somma_positivi\n"
        "class T(unittest.TestCase):\n    def test_base(self): self.assertEqual(somma_positivi([1, -2, 3]), 4)\n"
    )

    def finta_chat(motore, modello, messaggi, **kw):
        if kw.get("temperatura") == 0.0:
            # Greedy sbagliato: somma anche i negativi.
            return _blocco_codice("def somma_positivi(xs):\n    return sum(xs)\n", tst), {"token_generati": 30}
        if kw.get("seed") == 2002:
            # Candidato parallelo corretto.
            return _blocco_codice("def somma_positivi(xs):\n    return sum(x for x in xs if x > 0)\n", tst), {"token_generati": 35}
        return _blocco_codice("def somma_positivi(xs):\n    return sum(xs)\n", tst), {"token_generati": 30}

    esito = R3C.torneo_sintesi(MOTORE_TEST, "qwen3.5:4b", richiesta, hw=HW_T3, k_parallelo=4, chiama=finta_chat)
    assert esito["verificato"] is True
    assert esito["percorso"] == "torneo_parallelo"
    assert "x > 0" in (esito["codice"] or "")
    assert esito["telemetria"]["chiamate_llm"] == 4


def test_torneo_sintesi_rsa_combina_genitori_complementari():
    richiesta = (
        "Scrivi `pulisci(s)` che rimuove spazi ai bordi e mette in minuscolo.\n"
        ">>> pulisci('  Ciao ')\n'ciao'\n"
        ">>> pulisci('')\n''\n"
    )
    tst_a = (
        "import unittest\nfrom soluzione import pulisci\n"
        "class TA(unittest.TestCase):\n    def test_strip(self): self.assertEqual(pulisci('  abc  '), 'abc')\n"
    )
    tst_b = (
        "import unittest\nfrom soluzione import pulisci\n"
        "class TB(unittest.TestCase):\n    def test_lower(self): self.assertEqual(pulisci('ABC'), 'abc')\n"
    )

    def finta_chat(motore, modello, messaggi, **kw):
        sis = messaggi[0]["content"]
        if "soluzioni candidate parziali" in sis:
            # Round RSA: fonde strip() + lower().
            return _blocco_codice("def pulisci(s):\n    return s.strip().lower()\n", tst_a), {"token_generati": 45}
        if kw.get("temperatura") == 0.0:
            # Genitore A: fa solo strip(), fallisce lower.
            return _blocco_codice("def pulisci(s):\n    return s.strip()\n", tst_a), {"token_generati": 30}
        # Genitore B: fa solo lower(), fallisce strip.
        return _blocco_codice("def pulisci(s):\n    return s.lower()\n", tst_b), {"token_generati": 30}

    esito = R3C.torneo_sintesi(MOTORE_TEST, "qwen3.5:4b", richiesta, hw=HW_T3, k_parallelo=3, usa_rsa=True, chiama=finta_chat)
    assert esito["verificato"] is True
    assert esito["percorso"] == "rsa"
    assert "strip().lower()" in (esito["codice"] or "")


def test_seleziona_genitori_complementari_massimizza_copertura():
    c1 = C.Candidato(indice=0, codice="x=1", ast_ok=True, errore_sicurezza=False,
                     esiti={"t1": "passato", "t2": "passato", "t3": "fallito"})
    c2 = C.Candidato(indice=1, codice="x=1", ast_ok=True, errore_sicurezza=False,  # duplicato
                     esiti={"t1": "passato", "t2": "passato", "t3": "fallito"})
    c3 = C.Candidato(indice=2, codice="x=2", ast_ok=True, errore_sicurezza=False,
                     esiti={"t1": "fallito", "t2": "fallito", "t3": "passato"})
    gen = R3C.seleziona_genitori_complementari([c1, c2, c3], max_genitori=2)
    assert [g.indice for g in gen] == [0, 2]


# ========================= 2. Codice R3: Fail-Before-Fix & Torneo Repo =========================

REPO_BUGGY = {
    "app/sconto.py": (
        "def prezzo_finale(prezzo, sconto_pct):\n"
        "    # BUG: non blocca sconti > 100% dando prezzi negativi\n"
        "    return prezzo * (1 - sconto_pct / 100)\n"
    ),
    "tests/test_sconto.py": (
        "import unittest\n"
        "from app.sconto import prezzo_finale\n"
        "class TestBase(unittest.TestCase):\n"
        "    def test_normale(self):\n"
        "        self.assertAlmostEqual(prezzo_finale(100, 20), 80.0)\n"
    ),
}


def test_verifica_fail_before_fix_accetta_solo_riproduttori_veri():
    rip_buono = (
        "import unittest\n"
        "from app.sconto import prezzo_finale\n"
        "class TestBug(unittest.TestCase):\n"
        "    def test_non_negativo(self):\n"
        "        self.assertEqual(prezzo_finale(100, 150), 0.0)\n"
    )
    rip_gia_verde = (
        "import unittest\n"
        "from app.sconto import prezzo_finale\n"
        "class TestVerde(unittest.TestCase):\n"
        "    def test_ok(self):\n"
        "        self.assertAlmostEqual(prezzo_finale(100, 10), 90.0)\n"
    )
    rip_import_rotto = (
        "import unittest\n"
        "import modulo_inesistente_xyz\n"
        "class TestRotto(unittest.TestCase):\n"
        "    def test_x(self): pass\n"
    )

    assert R3C.verifica_fail_before_fix(REPO_BUGGY, rip_buono)["valido"] is True
    assert R3C.verifica_fail_before_fix(REPO_BUGGY, rip_gia_verde)["valido"] is False
    assert R3C.verifica_fail_before_fix(REPO_BUGGY, rip_import_rotto)["valido"] is False
    assert R3C.verifica_fail_before_fix(REPO_BUGGY, "def rotto(:\n")["valido"] is False


def test_torneo_repo_patch_blocca_patch_incompleta_grazie_a_fail_before_fix():
    rip_resp = (
        "```python file=test_riproduttore_verice.py\n"
        "import unittest\n"
        "from app.sconto import prezzo_finale\n"
        "class TestBug(unittest.TestCase):\n"
        "    def test_cap_zero(self):\n"
        "        self.assertEqual(prezzo_finale(100, 150), 0.0)\n"
        "```"
    )
    # Patch 0: modifica cosmetica che mantiene verdi i test esistenti ma NON corregge il bug!
    patch_incompleta = (
        "<<<<<<< CERCA file=app/sconto.py\n"
        "    return prezzo * (1 - sconto_pct / 100)\n"
        "=======\n"
        "    fattore = 1 - sconto_pct / 100\n"
        "    return prezzo * fattore\n"
        ">>>>>>> SOSTITUISCI"
    )
    # Patch 1: corregge davvero il bug bloccando il risultato a >= 0.0.
    patch_giusta = (
        "<<<<<<< CERCA file=app/sconto.py\n"
        "    return prezzo * (1 - sconto_pct / 100)\n"
        "=======\n"
        "    return max(0.0, prezzo * (1 - sconto_pct / 100))\n"
        ">>>>>>> SOSTITUISCI"
    )

    def finta_chat(motore, modello, messaggi, **kw):
        sis = messaggi[0]["content"]
        if "test_riproduttore_verice.py" in sis:
            return rip_resp, {"token_generati": 30}
        if kw.get("seed") == 3001:
            return patch_giusta, {"token_generati": 35}
        return patch_incompleta, {"token_generati": 35}

    esito = R3C.torneo_repo_patch(
        MOTORE_TEST, "qwen3.5:4b",
        "Il prezzo finale non deve mai diventare negativo se sconto_pct > 100.",
        REPO_BUGGY, hw=HW_T3, k_parallelo=3, usa_fail_before_fix=True, chiama=finta_chat,
    )
    assert esito["riproduttore"]["valido"] is True
    assert esito["ok"] is True and esito["applicata"] is True
    assert "max(0.0" in esito["nuovi"]["app/sconto.py"]


def test_estrai_modifiche_r3_recupera_blocco_python_file():
    testo = "```python file=app/sconto.py\ndef prezzo_finale(prezzo, sconto_pct):\n    return max(0.0, prezzo)\n```"
    mods = R3C._estrai_modifiche_r3(testo, REPO_BUGGY)
    assert len(mods) == 1 and mods[0].file == "app/sconto.py" and mods[0].completa is True


# ========================= 3. GRC R3: Risolutore Simbolico, Omoglifi, DCCD e Falsificatore =========================

def test_risolutore_vincoli_comparativi_e_unita():
    # Equivalenza esatta tra unità diverse: 3 giorni == 72 ore.
    v_eq = R3G.valuta_vincolo_comparativo("CT-01 prevede notifica entro 3 giorni.", "CT-01: notifica entro 72 ore.")
    assert v_eq is not None and v_eq["esito"] == "supportata"

    # Rilassamento limite superiore: 5 giorni > 72 ore → contraddetta.
    v_rel = R3G.valuta_vincolo_comparativo("CT-01 prevede notifica entro 5 giorni.", "CT-01: notifica entro 72 ore.")
    assert v_rel is not None and v_rel["esito"] == "contraddetta"

    # Indebolimento minimo: almeno 8 caratteri vs almeno 12 caratteri → contraddetta.
    v_min = R3G.valuta_vincolo_comparativo("Password di almeno 8 caratteri.", "Richiesti almeno 12 caratteri.")
    assert v_min is not None and v_min["esito"] == "contraddetta"

    # Direzione invertita: almeno 24 ore vs entro 24 ore → contraddetta.
    v_inv = R3G.valuta_vincolo_comparativo("Risposta in almeno 24 ore.", "Risposta entro 24 ore.")
    assert v_inv is not None and v_inv["esito"] == "contraddetta"

    # Valore puntuale che viola limite superiore.
    v_viol = R3G.valuta_vincolo_comparativo("Ritenzione fissata a 10 giorni.", "Ritenzione <= 7 giorni.")
    assert v_viol is not None and v_viol["esito"] == "contraddetta"

    # Dimensioni incompatibili → astensione (None).
    assert R3G.valuta_vincolo_comparativo("Almeno 12 caratteri.", "Entro 72 ore.") is None


def test_confronta_identificativi_rileva_omoglifi_e_refusi():
    v = R3G.confronta_identificativi("Riferimento pratica BF-1HTJO approvata.", "Codice pratica: BF-1HTJ0.")
    assert v is not None and v["esito"] == "contraddetta"
    assert v["affermato"] == "BF-1HTJO" and v["fonte"] == "BF-1HTJ0"
    assert R3G.confronta_identificativi("Codice BF-1HTJ0 confermato.", "Codice BF-1HTJ0.") is None
    assert R3G.confronta_identificativi("Controllo CT-014.", "Asset AS-014.") is None
    # Differenze di caratteri reali (non omoglifi) → astensione obbligatoria.
    assert R3G.confronta_identificativi("Controllo CT-014 attivo.", "Controllo CT-015 attivo.") is None
    assert R3G.confronta_identificativi("Pratica BF-1HTJA approvata.", "Pratica BF-1HTJB approvata.") is None


def test_grc_astensione_lavorativi_negazione_soggetti_e_12mesi_1anno():
    # 12 mesi == 1 anno (equivalenza esatta di calendario).
    v_anno = R3G.valuta_vincolo_comparativo("CT-05: conservazione log per 12 mesi.", "CT-05: conservazione log per 1 anno.")
    assert v_anno is not None and v_anno["esito"] == "supportata"
    v_entro_anno = R3G.valuta_vincolo_comparativo("CT-05: revisione entro 12 mesi.", "CT-05: revisione entro 1 anno.")
    assert v_entro_anno is not None and v_entro_anno["esito"] == "supportata"

    # Giorni lavorativi vs giorni di calendario/solari → astensione.
    assert R3G.valuta_vincolo_comparativo("Notifica entro 5 giorni lavorativi.", "Notifica entro 5 giorni.") is None
    assert R3G.valuta_vincolo_comparativo("Notifica entro 5 giorni lavorativi.", "Notifica entro 5 giorni di calendario.") is None
    assert R3G.valuta_vincolo_comparativo("Response within 3 business days.", "Response within 72 hours.") is None
    # Entrambi lavorativi: confronta correttamente.
    v_lav = R3G.valuta_vincolo_comparativo("Notifica entro 5 giorni lavorativi.", "Notifica entro 3 giorni lavorativi.")
    assert v_lav is not None and v_lav["esito"] == "contraddetta"

    # Negazione / eccezioni → astensione.
    assert R3G.valuta_vincolo_comparativo("CT-01 non prevede notifica entro 72 ore.", "CT-01: notifica entro 72 ore.") is None
    assert R3G.valuta_vincolo_comparativo("CT-01: notifica entro 72 ore salvo deroghe.", "CT-01: notifica entro 72 ore.") is None
    assert R3G.valuta_vincolo_comparativo("Nessun limite di 72 ore per la notifica.", "Notifica entro 72 ore.") is None

    # Soggetti diversi → astensione.
    assert R3G.valuta_vincolo_comparativo("CT-01: notifica entro 72 ore.", "CT-02: notifica entro 24 ore.") is None
    assert R3G.valuta_vincolo_comparativo("Password amministratori di almeno 14 caratteri.", "Password utenti standard di almeno 8 caratteri.") is None
    assert R3G.valuta_vincolo_comparativo("Backup giornalieri conservati per 30 giorni.", "Backup mensili conservati per 90 giorni.") is None
    assert R3G.valuta_vincolo_comparativo("Notifica incidenti entro 72 ore.", "Ripristino backup entro 24 ore.") is None


def test_verifica_affermazione_r3_simbolica_senza_chiamare_llm():
    chiamato = []

    def esplode(*a, **k):
        chiamato.append(1)
        raise AssertionError("Non dovrebbe chiamare il modello sui vincoli simbolici decisi in Python")

    aff = {"id": "AF1", "testo": "CT-01 richiede notifica degli incidenti entro 5 giorni."}
    ev = [{"ev_id": "E1", "id_blocco": "B1", "file": "policy.md", "testo": "CT-01: notifica incidenti entro 72 ore."}]
    ris = R3G.verifica_affermazione_r3(aff, ev, motore=MOTORE_TEST, modello="qwen3.5:4b", hw=HW_T3, chiama=esplode)
    assert not chiamato
    assert ris["esito"] == "contraddetta" and ris["confidenza"] == "deterministica"
    assert ris["metodo"] == "python_simbolico_vincolo"


def test_verifica_affermazione_r3_usa_dccd_su_gpu_e_diretta_su_cpu():
    aff = {"id": "AF2", "testo": "Il team esterno gestisce le chiavi HSM senza supervisione interna."}
    ev = [{"ev_id": "E1", "id_blocco": "B2", "file": "policy.md",
           "testo": "Le chiavi HSM sono gestite esclusivamente dal team sicurezza interno con doppia firma."}]

    chiamate_gpu = []

    def finta_gpu(motore, modello, messaggi, **kw):
        chiamate_gpu.append(kw.get("schema_json") is not None)
        if kw.get("schema_json") is None:
            return "La bozza dice team esterno, ma E1 dice team sicurezza interno.", {"token_generati": 15}
        return json.dumps({
            "motivazione": "E1 attribuisce la gestione al team interno",
            "id_evidenza": "E1",
            "valore_fonte": "team sicurezza interno",
            "valore_affermato": "team esterno",
            "esito": "contraddetta",
        }), {"token_generati": 20}

    ris_gpu = R3G.verifica_affermazione_r3(aff, ev, motore=MOTORE_TEST, modello="qwen3.5:4b", hw=HW_T3, chiama=finta_gpu)
    assert chiamate_gpu == [False, True]  # Passo 1 libero, Passo 2 vincolato (DCCD)
    assert ris_gpu["esito"] == "contraddetta" and ris_gpu.get("dccd_attivo") is True

    chiamate_cpu = []

    def finta_cpu(motore, modello, messaggi, **kw):
        chiamate_cpu.append(kw.get("schema_json") is not None)
        return json.dumps({
            "motivazione": "E1 dice team interno",
            "id_evidenza": "E1",
            "valore_fonte": "team sicurezza interno",
            "valore_affermato": "team esterno",
            "esito": "contraddetta",
        }), {"token_generati": 20}

    ris_cpu = R3G.verifica_affermazione_r3(aff, ev, motore=MOTORE_TEST, modello="qwen3.5:4b", hw=HW_CPU, chiama=finta_cpu)
    assert chiamate_cpu == [True]  # Su CPU T1: 1 chiamata diretta atomica
    assert ris_cpu["esito"] == "contraddetta" and ris_cpu.get("dccd_attivo") is False


def test_falsificatore_ancorato_accetta_solo_span_letterale_reale():
    aff = {"id": "AF3", "testo": "Il backup giornaliero viene conservato per 30 giorni."}
    ev = [{"ev_id": "E1", "file": "policy.md",
           "testo": "I backup giornalieri hanno ritenzione approvata di 30 giorni su storage cifrato."}]
    verdetto_llm = {"esito": "contraddetta", "confidenza": "media", "motivazione": "falso positivo del 4B"}
    verdetto_det = {"esito": "contraddetta", "confidenza": "deterministica", "motivazione": "regola Python"}

    # 1. Non interviene mai su verdetti deterministici.
    r_det = R3G.falsifica_rilievo_ancorato(aff, verdetto_det, ev, motore=MOTORE_TEST, modello="qwen3.5:4b",
                                           chiama=lambda *a, **k: (_ for _ in ()).throw(AssertionError("mai chiamato")))
    assert r_det["falsificato"] is False

    # 2. Scarta citazioni allucinate (non presenti verbatim nell'evidenza).
    r_hall = R3G.falsifica_rilievo_ancorato(
        aff, verdetto_llm, ev, motore=MOTORE_TEST, modello="qwen3.5:4b",
        chiama=lambda *a, **k: (json.dumps({
            "motivazione": "confermato", "id_evidenza": "E1",
            "citazione_letterale": "frase totalmente inventata dal modello", "falsificato": True,
        }), {}),
    )
    assert r_hall["falsificato"] is False and "non trovata" in r_hall["motivo"]

    # 3. Accetta solo se la citazione letterale esiste davvero nell'evidenza E1.
    r_ok = R3G.falsifica_rilievo_ancorato(
        aff, verdetto_llm, ev, motore=MOTORE_TEST, modello="qwen3.5:4b",
        chiama=lambda *a, **k: (json.dumps({
            "motivazione": "E1 conferma esattamente 30 giorni", "id_evidenza": "E1",
            "citazione_letterale": "ritenzione approvata di 30 giorni", "falsificato": True,
        }), {}),
    )
    assert r_ok["falsificato"] is True and r_ok["verificato_in_codice"] is True and r_ok["id_evidenza"] == "E1"
