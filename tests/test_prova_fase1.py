"""scripts/prova_fase1.py: il banco a tre bracci. Offline: Ollama è una funzione finta e i casi sono di un
dominio inventato (prestiti di una biblioteca), diverso da quelli misurati davvero."""
import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parents[1]


def _carica():
    spec = importlib.util.spec_from_file_location("prova_fase1", RADICE / "scripts" / "prova_fase1.py")
    modulo = importlib.util.module_from_spec(spec)
    sys.modules["prova_fase1"] = modulo
    spec.loader.exec_module(modulo)
    return modulo


P = _carica()
TESTO = "Tessera intestata a Nora Valli S.p.A. di Trento.\nMulta: € 1.234,50 entro il 5 marzo 2026.\nRinnovo non concesso."
DATI = {
    "dominio": "biblioteca", "descrizione": "Prestiti.",
    "campi": {"titolare": {"tipo": "testo", "prova": "citato"},
              "multa": {"tipo": "numero", "prova": "citato", "unita": ["eur"]},
              "scadenza": {"tipo": "data", "prova": "citato"},
              "rinnovo": {"tipo": "scelta", "prova": "scelto", "valori": ["concesso", "negato"]},
              "indirizzi": {"tipo": "lista_osservati", "prova": "osservato", "riconosci": ["ip", "dominio", "hash", "cve"]}},
    "casi": [{"id": "b1", "categoria": "pulito", "testo": TESTO,
              "atteso": {"titolare": "Nora Valli", "multa": 1234.5, "scadenza": "2026-03-05", "rinnovo": "negato",
                         "indirizzi": None}}],
}
EUR, DATA, TXT, LISTA = (DATI["campi"][k] for k in ("multa", "scadenza", "titolare", "indirizzi"))


# ── numeri, date, indicatori ────────────────────────────────────────────────

@pytest.mark.parametrize("scritto,atteso", [("1.234,56", 1234.56), ("84,50", 84.5), ("84.50", 84.5), (12, 12.0), ("€ 1.200", 1200.0),
                                            (None, None), ("null", None), (True, None), ("niente", None)])
def test_numero_all_italiana(scritto, atteso):
    assert P.numero(scritto) == atteso


@pytest.mark.parametrize("frase,sostenuto", [
    ("Totale € 84,50 da pagare", True), ("Totale 84,50 euro", True), ("Totale EUR 84.50", True),
    ("Consumo 84,50 kWh", False), ("Totale 84,5 euro", True), ("Totale 184,50 euro", False),
    ("Scade il 84,50", False)])
def test_il_numero_vale_solo_con_la_sua_unita(frase, sostenuto):
    assert (P.sostegno(EUR, 84.5, frase, frase) is None) is sostenuto


def test_un_numero_dentro_una_data_non_e_un_importo():
    c = {"tipo": "numero", "prova": "citato"}
    assert P.sostegno(c, 15, "Scade il 15/03/2026", "") is not None
    assert P.sostegno(c, 2, "Sono arrivate due copie", "") is None


@pytest.mark.parametrize("frase,ok", [("entro il 5 marzo 2026", True), ("entro il 05/03/2026", True), ("05.03.26", True),
                                      ("2026-03-05", True), ("entro il 5 marzo", True), ("entro il 5 marzo 2025", False),
                                      ("entro il 3 maggio 2026", False), ("entro marzo", False), ("1º luglio 2026", False)])
def test_date_italiane(frase, ok):
    assert (P.sostegno(DATA, "2026-03-05", frase, "anno 2026") is None) is ok


@pytest.mark.parametrize("frase", ["€ 1.245,50", "€1.245,50", "1.245,50 €", "1245,50€", "EUR 1.245,50", "1.245,50 euro.", "Euro 1245.50"])
def test_importi_italiani_con_ogni_scrittura_dell_euro(frase):
    c = {"tipo": "numero", "prova": "citato", "unita": ["eur", "€", "euro"]}
    assert P.sostegno(c, 1245.5, f"Totale: {frase}", "") is None
    assert P.sostegno(c, 12.455, f"Totale: {frase}", "") == P.sostegno(c, 245.5, f"Totale: {frase}", "") == "numero assente dalla frase"


@pytest.mark.parametrize("frase,data", [("8 febbraio 2027", "2027-02-08"), ("8 feb. 2027", "2027-02-08"), ("04-03-29", "2029-03-04"),
                                        ("2027-01-27", "2027-01-27"), ("27/01/27", "2027-01-27"), ("1° marzo 2027", "2027-03-01")])
def test_date_lunghe_e_brevi(frase, data):
    assert P.date_in(f"Scade il {frase}.") == [tuple(int(x) for x in data.split("-"))]
    assert P.sostegno(DATA, data, f"Scade il {frase}.", "") is None


def test_una_data_senza_anno_vale_solo_se_l_anno_e_nel_testo():
    assert P.sostegno(DATA, "2026-03-05", "entro il 5 marzo", "niente anno") == "data assente dalla frase"
    assert P.date_in("30 febbraio 2026 e 99/99/2026") == []


def test_riconoscitori_con_indirizzi_resi_innocui():
    impronta = "a" * 31 + "1"
    t = (f"Server 192.0.2[.]10 e hxxps://cattivo[.]example/a.php, file fattura.exe e nota.pdf, versione 999.1.1.1, "
         f"MD5 {impronta.upper()}, cve-2026-12345. Scrivi a uno@posta.example")
    assert P.osserva(t, ["ip", "dominio", "hash", "cve"]) == ["192.0.2.10", "cattivo.example", impronta, "CVE-2026-12345"]


# ── frasi ───────────────────────────────────────────────────────────────────

def test_frasi_tengono_righe_corte_e_abbreviazioni():
    assert P.frasi(TESTO) == ["Tessera intestata a Nora Valli S.p.A. di Trento.",
                              "Multa: € 1.234,50 entro il 5 marzo 2026.", "Rinnovo non concesso."]
    assert P.frasi("Vedi art. 5 e n. 12. Totale: 3\n\nOk") == ["Vedi art. 5 e n. 12.", "Totale: 3", "Ok"]


def test_nessun_carattere_del_testo_va_perso():
    senza = lambda s: "".join(s.split())       # noqa: E731
    assert senza("".join(P.frasi(TESTO))) == senza(TESTO)


# ── istruzioni e schema: cambia solo ciò che si misura ──────────────────────

def test_nudo_e_vincolato_hanno_le_stesse_istruzioni():
    n, v = (P.istruzioni(DATI, b).split("\n", 1) for b in ("nudo", "vincolato"))
    assert n[1] == v[1] and n[0] != v[0]                 # solo la prima riga, contro la cache condivisa
    assert P.schema(DATI, "nudo") is None and P.schema(DATI, "vincolato") is not None
    assert "null" not in P.istruzioni(DATI, "nudo").rsplit("di questa forma", 1)[1]      # l'esempio non suggerisce


def test_json_compatto_chiesto_allo_stesso_modo_in_ogni_braccio():
    for b in P.BRACCI:
        regola, forma = P.istruzioni(DATI, b).rsplit("\n", 1)[1].split(" di questa forma: ")
        assert "su una riga sola, senza spazi" in regola
        assert "\n" not in forma and '": ' not in forma and ', "' not in forma and json.loads(forma)


def test_nel_braccio_prova_il_modello_non_vede_gli_indicatori():
    assert "indirizzi" not in P.istruzioni(DATI, "prova") and "indirizzi" in P.istruzioni(DATI, "vincolato")
    p = P.schema(DATI, "prova")["properties"]
    assert "indirizzi" not in p and list(p["multa"]["properties"]) == ["frase", "valore"]     # prima la prova
    assert p["rinnovo"]["properties"]["valore"] == {"enum": ["concesso", "negato", None]}


def test_la_citazione_puo_essere_solo_il_numero_di_una_frase_che_esiste(finto, tmp_path):
    """Ricopiare la frase intera costa decine di token: lo schema non lo permette proprio."""
    p = P.schema(DATI, "prova", 3)["properties"]
    assert p["multa"]["properties"]["frase"] == {"enum": ["S1", "S2", "S3", None]}
    _esegui(finto, tmp_path / "r.jsonl")
    forma = finto[1][-1][1]
    assert forma["properties"]["titolare"]["properties"]["frase"]["enum"] == ["S1", "S2", "S3", None]   # TESTO ha 3 frasi


# ── controllo e voti ────────────────────────────────────────────────────────

def _prova(**campi):
    vuoto = {n: {"frase": None, "valore": None} for n in DATI["campi"] if n != "indirizzi"}
    return {"testo": json.dumps(vuoto | {k: {"frase": f, "valore": v} for k, (f, v) in campi.items()})}


def _voti(braccio, risposta, **k):
    return {v["campo"]: v for v in P.vota(DATI, DATI["casi"][0], braccio, risposta, **k)}


def test_un_valore_dimostrato_passa_e_uno_inventato_va_in_revisione():
    v = _voti("prova", _prova(titolare=("S1", "Nora Valli"), multa=("S2", 1234.5), scadenza=("S2", "2026-03-06")))
    assert (v["titolare"]["stato"], v["titolare"]["esito"]) == ("accettato", "giusto")
    assert (v["multa"]["stato"], v["multa"]["esito"]) == ("accettato", "giusto")
    assert (v["scadenza"]["stato"], v["scadenza"]["esito"]) == ("revisione", "errore")
    assert (v["rinnovo"]["stato"], v["rinnovo"]["esito"]) == ("accettato", "omissione")      # l'angolo cieco
    assert (v["indirizzi"]["stato"], v["indirizzi"]["esito"]) == ("accettato", "giusto")     # letto dal programma


def test_una_frase_sbagliata_o_inesistente_non_dimostra_nulla():
    for frase in ("S1", "S9", "", None, "boh"):
        assert _voti("prova", _prova(multa=(frase, 1234.5)))["multa"]["stato"] == "revisione", frase


def test_la_negazione_manda_in_revisione_ma_non_oltre_no():
    assert _voti("prova", _prova(rinnovo=("S3", "negato")))["rinnovo"]["motivo"] == "negazione o dubbio nella frase"
    t = "Pagare 10 euro entro e non oltre il 5 marzo 2026."
    assert P.controlla(DATA, "2026-03-05", "S1", t) == ("accettato", "")


def test_senza_prova_tutto_e_accettato_e_il_solo_controllo_si_calcola_a_parte():
    r = {"testo": json.dumps({"titolare": "Carlo", "multa": 1234.5, "scadenza": None, "rinnovo": None, "indirizzi": ["192.0.2.1"]})}
    v, c = _voti("vincolato", r), _voti("vincolato", r, solo_controllo=True)
    assert {x["stato"] for x in v.values()} == {"accettato"} and P.riassumi(list(v.values()))["silenziosi"] == 2
    assert c["titolare"]["stato"] == c["indirizzi"]["stato"] == "revisione" and c["multa"]["stato"] == "accettato"


@pytest.mark.parametrize("risposta", [{"testo": "non lo so"}, {"testo": "{\"titolare\": "}, {"testo": "[1]"},
                                      {"testo": "{}", "tagliata": True}])
def test_una_risposta_illeggibile_e_scartata_non_un_errore_silenzioso(risposta):
    s = P.riassumi(P.vota(DATI, DATI["casi"][0], "nudo", risposta))
    assert s["scartati"] == 5 and s["silenziosi"] == s["omissioni"] == 0


def test_non_indicato_vale_null_in_ogni_braccio():
    r = {"testo": json.dumps({"titolare": "non indicato", "multa": "null", "scadenza": "", "rinnovo": None, "indirizzi": []})}
    assert {v["esito"] for n, v in _voti("nudo", r).items() if n != "indirizzi"} == {"omissione"}


@pytest.mark.parametrize("a,b,giusto,simile", [("Nora Valli", "nora valli", True, False), ("Nora Valli", "Nora Valli S.p.A.", True, True),
                                               ("Aurora Energia Casa", "Aurora Energia Casa srl", True, True), ("il gruppo Falco", "Falco", True, False),
                                               ("Illumia", "lumia", False, False), ("Nora", "Nora Valli", False, False)])
def test_confronto_dei_nomi(a, b, giusto, simile):
    assert P._testo_uguale(a, b) == (giusto, simile)


def test_liste_un_indicatore_in_piu_e_un_errore_uno_in_meno_un_omissione():
    assert P.classifica(LISTA, ["a.example", "b.example"], ["b[.]example", "A.example"]) == "giusto"
    assert P.classifica(LISTA, ["a.example"], ["a.example", "x.example"]) == "errore"
    assert P.classifica(LISTA, ["a.example", "b.example"], ["a.example"]) == "omissione"


# ── casi ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("guasto", [
    lambda d: d.pop("dominio"), lambda d: d["campi"]["multa"].update(tipo="soldi"), lambda d: d["campi"]["multa"].update(prova="osservato"),
    lambda d: d["campi"]["indirizzi"].update(riconosci=["iban"]), lambda d: d["campi"]["rinnovo"].update(valori=[]),
    lambda d: d["casi"].append(d["casi"][0]), lambda d: d["casi"][0].update(categoria="boh"),
    lambda d: d["casi"][0]["atteso"].pop("multa"), lambda d: d["casi"][0]["atteso"].update(scadenza="presto"),
    lambda d: d["casi"][0]["atteso"].update(rinnovo="forse"), lambda d: d["casi"][0]["atteso"].update(multa="tanto")])
def test_casi_non_conformi(guasto):
    d = copy.deepcopy(DATI)
    P.valida_casi(d)
    guasto(d)
    with pytest.raises(P.ErroreCasi):
        P.valida_casi(d)


def test_un_atteso_che_il_testo_non_contiene_si_segnala():
    d = copy.deepcopy(DATI)
    assert P.dubbi_sui_casi(d) == []
    d["casi"][0]["atteso"]["multa"] = 99
    assert len(P.dubbi_sui_casi(d)) == 1 and "b1.multa" in P.dubbi_sui_casi(d)[0]


def test_si_segnala_anche_un_indicatore_nel_testo_quando_l_atteso_e_vuoto():
    d = copy.deepcopy(DATI)
    d["casi"][0]["testo"] += "\nInfo su catalogo.example"
    assert [x.split(":")[0] for x in P.dubbi_sui_casi(d)] == ["b1.indirizzi"]


def test_valida_dice_quali_campi_non_sono_spiegati(tmp_path, capsys):
    d = copy.deepcopy(DATI)
    d["campi"]["multa"]["descrizione"] = "importo da pagare"
    f = tmp_path / "b.json"
    f.write_text(json.dumps(d), encoding="utf-8")
    assert P.main(["--valida", "--casi", str(f)]) == 0
    detto = capsys.readouterr().out
    assert "senza «descrizione»" in detto and "titolare" in detto and "multa," not in detto and "meno di 60" in detto


def test_i_casi_nel_repo_sono_conformi():
    for p in P.CASI.glob("*.json"):
        P.carica_casi(p)


# ── verdetto ────────────────────────────────────────────────────────────────

def _s(silenziosi, omissioni=5, revisione=10, scartati=0, campi=300):
    return {"campi": campi, "silenziosi": silenziosi, "omissioni": omissioni, "revisione": revisione, "scartati": scartati}


def test_verdetto():
    v = lambda prova, casi=60, s=5.0, nudo=_s(15), vinc=_s(12): P.verdetto({"nudo": nudo, "vincolato": vinc, "prova": prova}, casi, s)[0]  # noqa: E731
    assert v(_s(4)) == "passa"
    assert v(_s(5)) == "non passa"                       # un terzo del migliore dei due, non del peggiore
    assert v(_s(4, omissioni=6)) == v(_s(4, revisione=60)) == v(_s(4, scartati=1)) == v(_s(4), s=10.1) == "non passa"
    assert v(_s(4), casi=59) == v(_s(0), vinc=_s(4)) == "non conclusivo"
    assert P.verdetto({"prova": _s(0)}, 60, 1)[0] == "non conclusivo"


# ── esecuzione, ripresa, rapporto ───────────────────────────────────────────

def _testata(**k):
    return {"versione": 1, "quando": "2026-12-16T09:00:00+00:00", "banco": "b", "casi": {"biblioteca": "c"}, "opzioni": {"num_ctx": 8192},
            "computer": {"sistema": "Linux", "cpu": "x", "ram_gib": 16.0, "gpu": [], "fascia": "T1"}} | k


@pytest.fixture
def finto(monkeypatch):
    chiamate = []

    def chiedi(url, modello, msg, forma, opzioni):
        chiamate.append((msg[0]["content"], forma))
        buona = {"titolare": "Nora Valli", "multa": 1234.5, "scadenza": "2026-03-05", "rinnovo": "concesso", "indirizzi": []}
        if "frase" in msg[0]["content"].split("di questa forma")[-1]:
            buona = {k: {"frase": {"titolare": "S1", "rinnovo": "S3"}.get(k, "S2"), "valore": v} for k, v in buona.items() if k != "indirizzi"}
        return {"testo": json.dumps(buona), "secondi": 1.0, "letti": 100, "scritti": 20, "tagliata": False}
    monkeypatch.setattr(P, "chiama", lambda *a, **k: {})
    return chiedi, chiamate


def _esegui(finto, uscita, **k):
    return P.esegui([DATI], ["m"], P.BRACCI, uscita, _testata(**k), P.OLLAMA, {"num_ctx": 8192}, chiedi=finto[0], avviso=lambda t: None)


def test_esegue_tre_bracci_e_riprende_senza_rifare(finto, tmp_path):
    f = tmp_path / "r.jsonl"
    righe = _esegui(finto, f)
    assert [r["braccio"] for r in righe] == list(P.BRACCI) and len(finto[1]) == 4          # 3 più il riscaldamento
    testo = f.read_text(encoding="utf-8")
    f.write_text(testo[:-30], encoding="utf-8")                                            # il PC si spegne a metà riga
    assert len(_esegui(finto, f)) == 3 and len(finto[1]) == 6
    assert [json.loads(r).get("braccio") for r in f.read_text(encoding="utf-8").splitlines()] == [None, *P.BRACCI]
    _esegui(finto, f)
    assert len(finto[1]) == 6                                                              # niente da rifare


def test_la_ripresa_rifiuta_un_banco_o_dei_casi_cambiati(finto, tmp_path):
    f = tmp_path / "r.jsonl"
    _esegui(finto, f)
    for cambio in ({"banco": "altro"}, {"casi": {"biblioteca": "altro"}}, {"opzioni": {}}):
        with pytest.raises(P.ErroreCasi):
            _esegui(finto, f, **cambio)


def test_il_rapporto_mostra_bracci_verdetto_e_nessun_dato_della_macchina(finto, tmp_path):
    md = P.rapporto(_testata(), [DATI], _esegui(finto, tmp_path / "r.jsonl"))
    assert "| Nudo | 4/5 | 1 (" in md and "| Prova | 4/5 | 0 (" in md and "Vincolato + controllo" in md
    assert "**non conclusivo**" in md and "solo 1 casi su 60" in md
    assert md.index("## Verdetto") < md.index("## m · biblioteca") and "testi.\n\n## Verdetto\n\n|" in md
    assert set(P.computer()) == {"sistema", "cpu", "ram_gib", "gpu", "fascia"}


def test_bracci_con_testi_diversi_non_si_confrontano(finto, tmp_path):
    due = copy.deepcopy(DATI)
    due["casi"].append(due["casi"][0] | {"id": "b2"})
    righe = P.esegui([due], ["m"], P.BRACCI, tmp_path / "r.jsonl", _testata(), P.OLLAMA, {}, chiedi=finto[0], avviso=lambda t: None)
    assert "misura incompleta" in P.rapporto(_testata(), [due], righe[:-1])


def test_parla_solo_con_questa_macchina():
    with pytest.raises(ValueError, match="non locale"):
        P.chiama("http://192.0.2.1:11434", "/api/tags")
    assert P.main(["--modelli", "m", "--url", "http://esempio.example", "--casi", str(RADICE / "non-esiste.json")]) == 2


def test_impronta_uguale_con_gli_a_capo_di_windows(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes("è\nb\n".encode())
    b.write_bytes("è\r\nb\r\n".encode())
    assert P.impronta(a) == P.impronta(b)
