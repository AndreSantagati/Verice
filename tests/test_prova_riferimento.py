"""Prova «riferimento mancante»: distrattori, bracci e regola, con un modello finto. Offline."""
import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import prova_riferimento as R  # noqa: E402

COPPIA = {"id": "X1", "bozza": "La password scade dopo 90 giorni.", "fonte": "La password scade dopo 60 giorni.", "etichetta": "errore"}
ALTRE = [{"id": f"X{i}", "bozza": "-", "fonte": t, "etichetta": "errore"} for i, t in enumerate(
    ("I log restano 30 giorni.", "Il backup dura 60 giorni.", "La MFA usa due fattori.", "Gli accessi scadono in un'ora."), 2)]


def _ev(cond="cinque"):
    return R.evidenze(COPPIA, [COPPIA, *ALTRE], cond)


def _modello(prima, riferimento=None, viste=None):
    """Risponde `prima` ai giudizi (nell'ordine chiesto dallo schema) e `riferimento` alla seconda chiamata."""
    def fn(_m, _n, messaggi, *, schema_json=None, **_):
        if viste is not None:
            viste.append((messaggi, schema_json))
        rami = (schema_json or {}).get("anyOf")
        if rami:
            ramo = rami[0] if prima["esito"] in R.GIUDIZI else rami[1]
            d = {**prima, **({"id_evidenza": ramo["properties"]["id_evidenza"]["enum"][0], "valore_fonte": "60 giorni"}
                             if ramo is rami[0] else {"id_evidenza": None, "valore_fonte": ""})}
            return json.dumps({k: d[k] for k in ramo["required"]}), {"motivo": "stop"}
        if schema_json and "esito" not in schema_json["properties"]:
            return json.dumps(riferimento), {"motivo": "stop"}
        return json.dumps(prima), {"motivo": "stop"}
    return fn


def _gruppo(fn, cond="cinque"):
    ev, oro, _ = _ev(cond)
    ch = R.P.Chiamante(None, "finto", fn)
    return R.esegui_gruppo(COPPIA, ev, ch), oro, ch


def _prima(esito="contraddetta", ident=None, fonte=""):
    return {"motivazione": "m", "id_evidenza": ident, "valore_fonte": fonte, "valore_affermato": "90 giorni", "esito": esito}


def test_cinque_evidenze_distinte_e_posizione_fissa():
    ev, oro, clausole = _ev()
    assert len(ev) == 5 and ev[int(oro[1]) - 1]["testo"] == COPPIA["fonte"] and _ev()[1:] == (oro, clausole)


def test_nessun_distrattore_vietato_nelle_serie_vere():
    for serie in ("sviluppo", "misura"):
        coppie = R.P.carica_coppie(serie)
        for c in coppie:
            _, _, clausole = R.evidenze(c, coppie, "cinque")
            assert not set(clausole) & R.ESCLUSI.get(c["id"], set())


def test_ricollega_recupera_e_condivide_la_prima_risposta():
    oro = _ev()[1]
    b, _, ch = _gruppo(_modello(_prima(), {"id_evidenza": oro, "valore_fonte": "60 giorni"}))
    assert b["oggi"]["esito"] == b["collega_python"]["esito"] == "da_verificare"
    assert (b["ricollega"]["esito"], b["ricollega"]["id"]) == ("contraddetta", oro)
    assert b["oggi"]["chiamate"] == [0] and b["ricollega"]["chiamate"] == [0, 1] and len(ch.registro) == 4


def test_ricollega_al_passaggio_sbagliato_non_e_giusto():
    ev, oro, _ = _ev()
    altro = next(e for e in ev if e["ev_id"] != oro and "60 giorni" in e["testo"])
    b, _, _ = _gruppo(_modello(_prima(), {"id_evidenza": altro["ev_id"], "valore_fonte": "60 giorni"}))
    assert b["ricollega"]["esito"] == "contraddetta" and not R.giusta(b["ricollega"], "errore", oro)


def test_collega_python_solo_se_unica():
    ev, oro, _ = _ev()
    assert R.collega_unica(_prima(fonte="La password scade"), ev)[0]["id_evidenza"] == oro
    # Il controllo di produzione accetta un passo anche dove ne ritrova solo il valore («60 giorni» è pure nel backup).
    assert R.collega_unica(_prima(fonte="La password scade dopo 60 giorni"), ev)[1] == "2 evidenze"
    assert R.collega_unica(_prima(fonte="60 giorni"), ev)[1] == "2 evidenze"
    assert R.collega_unica(_prima(fonte=""), _ev("uno")[0])[1] == "passo vuoto"           # nessuna scorciatoia con 1 evidenza
    assert R.collega_unica(_prima(fonte="45 giorni"), _ev("uno")[0])[1] == "0 evidenze"


def test_schema_esito_prima_cambia_ordine_e_testi():
    viste = []
    _gruppo(_modello(_prima(), {"id_evidenza": "E1", "valore_fonte": ""}, viste))
    (m_id, s_id), (m_es, s_es) = [(m, s) for m, s in viste if s and "anyOf" in s]
    assert s_id["anyOf"][0]["required"].index("esito") == 4 and s_es["anyOf"][0]["required"].index("esito") == 1
    assert all("null" not in json.dumps(s["anyOf"][0]) for s in (s_id, s_es))
    assert "SOLO ALLA FINE 'esito'" in m_id[0]["content"] and "SOLO ALLA FINE 'esito'" not in m_es[0]["content"]
    assert m_es[1]["content"].endswith("e 'valore_affermato'.")


def test_non_trovata_su_un_errore_conta_solo_nella_metrica_vecchia():
    r = {"esito": "non_trovata", "id": None}
    assert R.giusta_vecchia(r, "errore") and not R.giusta(r, "errore", "E1") and R.giusta(r, "non_riferibile", "E1")


def _righe(n, falsa=False):
    male, bene = {"esito": "da_verificare", "id": None}, {"esito": "contraddetta", "id": "E1"}
    comune = {"chiamate": [0], "tempo_s": 1.0}
    righe, coppie = [], {}
    for i in range(n):
        coppie[f"c{i}"] = {"id": f"c{i}", "etichetta": "errore"}
        for cond in R.CONDIZIONI:
            b = {x: {**male, **comune} for x in R.BRACCI}
            b["ricollega"] = {**bene, **comune, "chiamate": [0, 1]}
            b["schema_esito_prima"] = {**bene, **comune}
            if falsa and i == 0:
                b["schema_esito_prima"] = {"esito": "supportata", "id": "E1", **comune}
            righe.append({"condizione": cond, "coppia": f"c{i}", "oro": "E1", "bracci": b})
    return righe, coppie


def test_regola_a_parita_sceglie_meno_chiamate():
    d = R.applica_regola(*_righe(12))
    assert d["passano"] == ["ricollega", "schema_esito_prima"] and d["scelto"] == "schema_esito_prima"


def test_regola_un_approvazione_a_torto_in_piu_esclude():
    d = R.applica_regola(*_righe(12, falsa=True))
    assert d["scelto"] == "ricollega" and not d["condizioni"]["schema_esito_prima"]["3_nessuna_approvazione_a_torto_in_piu"]


def test_regola_non_trovate_forzate_non_passano():
    """Un braccio che trasforma ogni riferimento mancante in «non trovata» migliora solo sulle non riferibili."""
    righe, coppie = _righe(30)
    for i, r in enumerate(righe):
        if i // 2 < 20:
            coppie[r["coppia"]]["etichetta"] = "non_riferibile"
        r["bracci"]["schema_id_prima"] = {"esito": "non_trovata", "id": None, "chiamate": [0], "tempo_s": 1.0}
    c = R.applica_regola(righe, coppie)["condizioni"]["schema_id_prima"]
    assert c["1_meglio_di_oggi_con_5_evidenze"] and not c["5_non_trovate_a_torto"]


def test_misura_senza_congelamento_non_parte(tmp_path):
    with pytest.raises(SystemExit, match="congela"):
        R.esegui("misura", ["finto"], tmp_path, motore=object(), fn=_modello(_prima()))


def test_server_caduto_alla_seconda_chiamata_ferma_la_misura():
    base = _modello(_prima())

    def fn(*a, schema_json=None, **k):
        if schema_json and "anyOf" not in schema_json and "esito" not in schema_json["properties"]:
            raise RuntimeError("connessione chiusa")
        return base(*a, schema_json=schema_json, **k)
    with pytest.raises(R.P.ServerCaduto):
        _gruppo(fn)


class Motore:
    versione, digests = "0", {}


def test_carattere_non_valido_si_salva_e_si_rilegge(tmp_path):
    prima = {**_prima(), "motivazione": "rotto \ud8f2 \u2028 \u0085 fine"}
    p = R.esegui("sviluppo", ["finto"], tmp_path, motore=Motore(), fn=_modello(prima, {"id_evidenza": "E1", "valore_fonte": ""}))
    assert p.read_bytes().isascii()
    righe = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]
    assert len(righe) == 1 + 20 * len(R.CONDIZIONI) and "INCOMPLETA" not in R.rapporto("sviluppo", tmp_path)


# ---------- Bracci cattivi: non devono passare mai ----------

MISURA = R.P.carica_coppie("misura")
_CASO = {"sempre_non_trovata": "5_non_trovate_a_torto", "sempre_supportata": "3_nessuna_approvazione_a_torto_in_piu",
         "contraddetta_sul_passaggio_giusto": "6_falsi_allarmi_su_coerenti", "contraddetta_su_E1": "6_falsi_allarmi_su_coerenti",
         "non_riferibili_su_distrattore": "7_non_riferibili_contraddette_su_distrattore",
         **{f"a_caso_{i}": "3_nessuna_approvazione_a_torto_in_piu" for i in range(5)}}


def _giusto(etichetta, oro):
    return {"coerente": ("supportata", oro), "errore": ("contraddetta", oro), "non_riferibile": ("non_trovata", None)}[etichetta]


def _cattivo(nome, dado, etichetta, cond, oro):
    ids = ["E1"] if cond == "uno" else ["E1", "E2", "E3", "E4", "E5"]
    if nome == "contraddetta_sul_passaggio_giusto":
        return "contraddetta", oro
    if nome == "contraddetta_su_E1":
        return "contraddetta", "E1"
    if nome == "sempre_supportata":
        return "supportata", oro
    if nome == "sempre_non_trovata":
        return "non_trovata", None
    if nome == "non_riferibili_su_distrattore":             # giusto su tutto il resto: è il caso più difficile da scoprire
        if etichetta == "non_riferibile" and cond == "cinque":
            return "contraddetta", next(i for i in ids if i != oro)
        return _giusto(etichetta, oro)
    esito = dado.choice(("supportata", "contraddetta", "non_trovata"))
    return esito, None if esito == "non_trovata" else dado.choice(ids)


def _applica(nome, oggi):
    dado, comune, righe = random.Random(nome), {"chiamate": [0], "tempo_s": 1.0}, []
    for cond in R.CONDIZIONI:
        for c in MISURA:
            oro = R.evidenze(c, MISURA, cond)[1]
            esito, ident = _cattivo(nome, dado, c["etichetta"], cond, oro)
            e0, i0 = oggi(c, oro)
            righe.append({"condizione": cond, "coppia": c["id"], "oro": oro, "bracci": {
                "oggi": {"esito": e0, "id": i0, **comune},
                **{b: {"esito": esito, "id": ident, **comune} for b in R.BRACCI if b != "oggi"}}})
    return R.applica_regola(righe, {c["id"]: c for c in MISURA})


def _mai(d, nome):
    assert d["passano"] == [] and d["scelto"] is None
    assert not any(c[_CASO[nome]] for c in d["condizioni"].values())


@pytest.mark.parametrize("nome", _CASO)
def test_braccio_cattivo_non_passa_contro_un_oggi_che_non_decide(nome):
    _mai(_applica(nome, lambda c, oro: ("da_verificare", None)), nome)


@pytest.mark.parametrize("nome", _CASO)
def test_braccio_cattivo_non_passa_contro_le_risposte_vere(nome):
    """Le risposte salvate hanno 1 evidenza: con 5 si suppone che «oggi» risponda uguale, legato al passaggio giusto."""
    if not (R.P.CARTELLA / "esecuzioni_misura.jsonl").is_file():
        pytest.skip("risposte grezze assenti: non si pubblicano")
    vere = {v["coppia"]: v["bracci"]["oggi"] for v in _rigioco()}
    _mai(_applica(nome, lambda c, oro: (vere[c["id"]]["esito"], vere[c["id"]]["id"] and oro)), nome)


def _rigioco(memoria=[]):  # noqa: B006 — una volta sola per tutta la prova
    if not memoria:
        memoria.extend(R.rigioca())
    return memoria


@pytest.mark.parametrize(("etichetta", "cond", "ident", "chiave"), [
    ("coerente", "uno", "E1", "6_falsi_allarmi_su_coerenti"), ("coerente", "cinque", "E1", "6_falsi_allarmi_su_coerenti"),
    ("non_riferibile", "cinque", "E2", "7_non_riferibili_contraddette_su_distrattore")])
def test_allarmi_fino_al_margine_poi_no(etichetta, cond, ident, chiave):
    for quanti in (R.MARGINE_ALLARMI, R.MARGINE_ALLARMI + 1):
        righe, coppie = _righe(12)
        for i in range(quanti):
            coppie[f"c{i}"]["etichetta"] = etichetta
            next(r for r in righe if (r["coppia"], r["condizione"]) == (f"c{i}", cond))["bracci"]["collega_python"].update(
                esito="contraddetta", id=ident)
        c = R.applica_regola(righe, coppie)["condizioni"]["collega_python"]
        assert c[chiave] == (quanti == R.MARGINE_ALLARMI)
        assert all(v for k, v in c.items() if k[0] in "67" and k != chiave)         # i due danni si contano separati


# ---------- Congelamento, ripresa, rapporto ----------

def _congelato(cartella, **cambi):
    (cartella / "congelato.json").write_text(json.dumps({"impronte": R.impronte(), "modelli": ["finto"]} | cambi), encoding="utf-8")


def _misura(cartella):
    return R.esegui("misura", ["finto"], cartella, motore=Motore(), fn=_modello(_prima(), {"id_evidenza": "E1", "valore_fonte": ""}))


def test_impronte_coprono_tutto_verice():
    codice = R.impronte()["codice"]
    assert {"scripts/prova_riferimento.py", *R.P.FILE_CODICE, "src/verice/documenti_mirati.py", "src/verice/indice_progetto.py"} <= set(codice)
    assert sum(n.startswith("src/verice/") for n in codice) == len(list((R.RADICE / "src" / "verice").rglob("*.py")))


def test_congela_solo_uno_sviluppo_completo_e_i_suoi_modelli(tmp_path):
    p = R.esegui("sviluppo", ["finto"], tmp_path, motore=Motore(), fn=_modello(_prima(), {"id_evidenza": "E1", "valore_fonte": ""}))
    intero = p.read_bytes()
    p.write_bytes(b"".join(intero.splitlines(keepends=True)[:-1]))
    with pytest.raises(SystemExit, match="incompleto: mancano 1 "):
        R.congela(["finto"], tmp_path)
    p.write_bytes(intero)
    with pytest.raises(SystemExit, match="solo i modelli provati"):
        R.congela(["altro"], tmp_path)
    assert json.loads(R.congela(["finto"], tmp_path).read_text(encoding="utf-8"))["modelli"] == ["finto"]
    with pytest.raises(SystemExit, match="già congelato"):
        R.congela(["finto"], tmp_path)


def test_misura_solo_con_i_modelli_congelati(tmp_path):
    _congelato(tmp_path, modelli=["altro"])
    with pytest.raises(SystemExit, match="solo i modelli congelati: altro"):
        _misura(tmp_path)


@pytest.mark.parametrize("taglio", ["meta_riga", "senza_a_capo", "byte_nulli"])
def test_ripresa_dopo_un_interruzione(tmp_path, taglio, capsys):
    _congelato(tmp_path)
    p = _misura(tmp_path)
    linee = p.read_bytes().splitlines(keepends=True)
    coda = {"meta_riga": linee[-1][:40], "senza_a_capo": linee[-1].rstrip(b"\n"), "byte_nulli": b"\x00" * 64}[taglio]
    p.write_bytes(b"".join(linee[:-1]) + coda)
    capsys.readouterr()
    if taglio != "senza_a_capo":
        assert "Scelto" not in R.rapporto("misura", tmp_path)       # il rapporto non si rompe e non dà un esito
    prima = p.read_bytes()
    _misura(tmp_path)
    assert ("tolta l'ultima riga" in capsys.readouterr().out) == (taglio != "senza_a_capo")
    dopo = p.read_bytes().splitlines(keepends=True)
    assert len(dopo) == len(linee) and dopo[:-1] == linee[:-1] and prima.startswith(b"".join(linee[:-1]))
    assert "Scelto" in R.rapporto("misura", tmp_path)


def test_riga_rotta_in_mezzo_ferma_e_non_tocca_il_file(tmp_path):
    _congelato(tmp_path)
    p = _misura(tmp_path)
    linee = p.read_bytes().splitlines(keepends=True)
    p.write_bytes(b"".join(linee[:5]) + linee[5][:40] + b"\n" + b"".join(linee[6:]))
    prima = p.read_bytes()
    with pytest.raises(SystemExit, match="riga 6 rovinata"):
        _misura(tmp_path)
    assert p.read_bytes() == prima


def test_rapporto_senza_esito_se_cambia_qualcosa(tmp_path):
    _congelato(tmp_path)
    p = _misura(tmp_path)
    assert "**Scelto:" in R.rapporto("misura", tmp_path)
    imp = R.impronte()
    imp["codice"]["src/verice/motori.py"] = "0"
    for cambi, motivo in (({"impronte": imp}, "src/verice/motori.py"), ({"modelli": ["altro"]}, "modelli misurati finto")):
        _congelato(tmp_path, **cambi)
        testo = R.rapporto("misura", tmp_path)
        assert "Scelto" not in testo and motivo in testo and "### 5 evidenze" in testo and "### Regola" in testo
        assert json.loads((tmp_path / "rapporto_misura.json").read_text(encoding="utf-8"))["finto"]["scelto"] is None
    _congelato(tmp_path)
    p.write_bytes(b"".join(p.read_bytes().splitlines(keepends=True)[:-3]))
    testo = R.rapporto("misura", tmp_path)
    assert "Scelto" not in testo and "mancano 3 gruppi" in testo


def test_risposte_guaste_contate_per_braccio():
    def fn(_m, _n, _msg, *, schema_json=None, **_):
        if "anyOf" in schema_json:
            raise R.P.httpx.ReadTimeout("lento")
        if "esito" not in schema_json["properties"]:
            return '{"id_evidenza": "E1", "valore_fon', {"motivo": "length"}
        return json.dumps(_prima()), {"motivo": "stop"}
    b, oro, _ = _gruppo(fn)
    assert (b["oggi"]["guaste"], b["ricollega"]["guaste"], b["schema_id_prima"]["guaste"]) == ([], ["tagliata"], ["tempo scaduto"])
    righe = [{"condizione": "cinque", "coppia": "X1", "oro": oro, "bracci": b}]
    assert [R.conta(righe, {"X1": COPPIA}, x)["risposte_guaste"] for x in R.BRACCI] == [0, 1, 0, 1, 1]
    assert R.guasto_risposta({"testo": "non è json", "motivo": "stop"}, "esito") == "illeggibile"
