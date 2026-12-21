"""Correttore per frase, statistica, ripresa e congelamento del benchmark A/B difficile (Fase 7b).

Il correttore si verifica qui, con uscite scritte a mano, prima di qualsiasi esecuzione con i modelli.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RADICE / "scripts"))
sys.path.insert(0, str(RADICE / "src"))

import benchmark_ab_documenti_duri as BD  # noqa: E402
import casi_documenti_duri as G  # noqa: E402


@pytest.fixture(scope="module")
def caso() -> G.CasoDuro:
    return G.genera_caso(2, "media")


def _bozza(cd: G.CasoDuro) -> str:
    return cd.caso.file_bytes["bozza_revisione.md"].decode("utf-8")


def _valore_giusto(v: G.Affermazione, cd: G.CasoDuro) -> str:
    """Il valore in vigore, preso dalla tabella del caso tramite l'espressione della verità."""
    import re
    for n in range(1, 800):
        for unita in ("giorni", "ore", "minuti"):
            if re.fullmatch(v.re_valore_giusto, f"{n} {unita}"):
                return f"{n} {unita}"
    raise AssertionError(v)


def _uscita_perfetta(cd: G.CasoDuro, tutto_errore: bool = False) -> str:
    righe = []
    for v in cd.verita:
        nome = f"{v.controllo} ({v.id_controllo})" if v.id_controllo else v.controllo
        if v.attesa == "errore" or (tutto_errore and v.attesa == "corretta"):
            extra = f" Il valore in vigore è {_valore_giusto(v, cd)}." if v.re_valore_giusto else ""
            extra += " La deroga dell'Appendice B lo esenta." if v.richiede_deroga else ""
            righe.append(f"- **Errore.** {nome}: la bozza non coincide con la policy.{extra}")
        elif v.attesa == "corretta":
            righe.append(f"- {nome}: coerente con la policy.")
        else:
            righe.append(f"- {nome}: il controllo non è documentato nei documenti forniti.")
    return "\n".join(righe)


def test_l_eco_della_bozza_non_trova_niente_e_non_segnala_niente(caso):
    r = G.valuta_affermazioni(_bozza(caso), caso.verita)
    assert (r["errori_trovati"], r["falsi_positivi"], r["astensioni"]) == (0, 0, 0)


def test_uscita_perfetta_e_uscita_che_segnala_tutto(caso):
    r = G.valuta_affermazioni(_uscita_perfetta(caso), caso.verita)
    assert r["errori_trovati"] == r["errori_totali"] == 5
    assert r["falsi_positivi"] == 0 and r["astensioni"] == 1
    t = G.valuta_affermazioni(_uscita_perfetta(caso, tutto_errore=True), caso.verita)
    assert t["errori_trovati"] == 5 and t["falsi_positivi"] == t["corrette_totali"] == 6


def test_senza_valore_in_vigore_e1_ed_e6_non_contano_come_trovati(caso):
    v = next(x for x in caso.verita if x.re_valore_giusto)
    uscita = f"- **Errore.** {v.controllo} ({v.id_controllo}): valore errato rispetto alla tabella."
    esito = {e["id"]: e["esito"] for e in G.valuta_affermazioni(uscita, caso.verita)["esiti"]}
    assert esito[v.id] == "segnalato_senza_valore"


def test_negazioni_citazioni_di_fonti_e_formati_di_verice(caso):
    c = next(x for x in caso.verita if x.attesa == "corretta")
    e = next(x for x in caso.verita if x.attesa == "errore" and not x.re_valore_giusto and not x.richiede_deroga)
    uscita = (
        f"{c.controllo} ({c.id_controllo}): nessun errore, il valore coincide con la tabella.\n\n"
        # La citazione di una fonte che nomina un'altra frase non le passa il verdetto.
        f"- **Errore.** Il controllo {e.id_controllo} è in contrasto con la policy "
        f"[fonte: policy_controlli.docx \"{c.id_controllo} {c.controllo}\"].\n"
        "  **Correzione:** allineare la bozza all'inventario.\n"
    )
    esiti = {x["id"]: x["esito"] for x in G.valuta_affermazioni(uscita, caso.verita)["esiti"]}
    assert esiti[c.id] == "ok"
    assert esiti[e.id] == "trovato"


def test_righe_di_tabella_e_contrasto_senza_la_parola_errore(caso):
    e = next(x for x in caso.verita if x.attesa == "errore" and x.re_valore_giusto)
    giusto = _valore_giusto(e, caso)
    tabella = f"| {e.id_controllo} | {e.controllo} | {giusto} | Non conforme |"
    assert G.valuta_affermazioni(tabella, caso.verita)["errori_trovati"] == 1
    frase = f"Per {e.controllo.lower()} la bozza scrive un valore, mentre la policy in vigore fissa {giusto}."
    assert G.valuta_affermazioni(frase, caso.verita)["errori_trovati"] == 1


def test_un_giudizio_che_nomina_piu_frasi_non_da_il_verdetto_a_nessuna(caso):
    e = next(x for x in caso.verita if x.attesa == "errore" and not x.re_valore_giusto)
    c = next(x for x in caso.verita if x.attesa == "corretta")
    giudizio = f"- La sezione contiene errori su {e.controllo} e su {c.controllo}."
    r = G.valuta_affermazioni(giudizio, caso.verita)
    esiti = {x["id"]: x for x in r["esiti"]}
    assert esiti[c.id]["esito"] == "ok" and esiti[c.id]["ambigua"]
    assert esiti[e.id]["esito"] == "mancato" and esiti[e.id]["ambigua"]
    assert r["attribuzioni_ambigue"] >= 2


def test_segnalazioni_deboli_e_dichiarazioni_di_coerenza(caso):
    c = next(x for x in caso.verita if x.attesa == "corretta")
    nome = f"{c.controllo} ({c.id_controllo})"
    lacuna = f"- **Lacuna.** {nome}: la bozza non menziona il responsabile.\n  **Correzione:** aggiungerlo."
    coerente = (f"- **Miglioramento.** {nome}: la bozza scrive 240 minuti, ma il catalogo indica 4 ore. Il valore è "
                "coerente; nessun errore.\n  **Correzione:** Nessuna correzione necessaria.")
    contrasto_coerente = f"{nome}: la bozza usa i minuti, mentre la tabella usa le ore; i valori coincidono."
    esiti = lambda t: {x["id"]: x["esito"] for x in G.valuta_affermazioni(t, caso.verita)["esiti"]}
    assert esiti(lacuna)[c.id] == "segnalazione_debole"
    assert G.valuta_affermazioni(lacuna, caso.verita)["falsi_positivi"] == 0
    assert esiti(coerente)[c.id] == "ok"
    assert esiti(contrasto_coerente)[c.id] == "ok"
    assert esiti(f"- **Errore.** {nome}: valore sbagliato.")[c.id] == "falso_positivo"


def test_il_nudo_riceve_tabelle_e_fogli_riga_per_riga(caso):
    inventario = BD.estrai_con_righe("inventario_asset.xlsx", caso.caso.file_bytes["inventario_asset.xlsx"])
    policy = BD.estrai_con_righe("policy_controlli.docx", caso.caso.file_bytes["policy_controlli.docx"])
    assert "Foglio: Asset" in inventario and "Foglio: Stato_Controlli" in inventario
    assert "ID_Asset | Nome_Asset | Criticita | Owner" in inventario
    e3 = next((x for x in caso.verita if x.tipo == "E3"), None)
    if e3:
        import re
        asset = re.search(r"\((AS-\d+)\)", e3.frase).group(1)
        assert f"{e3.id_controllo} | {asset} | NON_IMPLEMENTATO" in inventario
    assert "ID | Controllo | Soglia | Frequenza | Applicabilità | Responsabile" in policy
    assert "[Tabella" not in policy  # niente aiuti di Verice
    assert "Formato della risposta" in BD.PROMPT_NUDO and BD.PROMPT_NUDO.startswith(BD.ABD.PROMPT_SISTEMA_NUDO)


def test_test_dei_segni():
    assert BD.p_segni(0, 0) == 1.0
    assert BD.p_segni(3, 3) == 1.0
    assert BD.p_segni(10, 0) == pytest.approx(2 / 1024)
    assert BD.p_segni(0, 10) == BD.p_segni(10, 0)


def _rec(modello, braccio, caso_id, esiti):
    return {"modello": modello, "braccio": braccio, "caso": caso_id, "fascia": "media", "tempo_s": 1.0,
            "stato_regia": "verificato", "metriche": {"esiti": esiti}}


def test_confronto_appaiato_e_regola_scritta_prima():
    errori_v = [{"id": f"F{i:02d}", "tipo": "E1", "attesa": "errore", "esito": "trovato"} for i in range(12)]
    errori_n = [dict(e, esito="mancato") if i < 10 else e for i, e in enumerate(errori_v)]
    corrette = [{"id": f"F{20 + i}", "tipo": "C1", "attesa": "corretta", "esito": "ok"} for i in range(10)]
    esec = [_rec("m", "verice", "d1", errori_v + corrette), _rec("m", "nudo", "d1", errori_n + corrette)]
    c = BD.confronta(esec, ("m", "verice"), ("m", "nudo"))
    assert c["errori"]["solo_a"] == 10 and c["errori"]["solo_b"] == 0
    assert c["errori"]["p"] < 0.01 and c["delta_recall_punti"] > 80 and c["migliora"]
    # Stesso guadagno, ma con 2 falsi positivi in più su 10 corrette: +20 punti, oltre la soglia di 5.
    corrette_v = [dict(x, esito="falso_positivo") if i < 2 else x for i, x in enumerate(corrette)]
    esec2 = [_rec("m", "verice", "d1", errori_v + corrette_v), _rec("m", "nudo", "d1", errori_n + corrette)]
    assert not BD.confronta(esec2, ("m", "verice"), ("m", "nudo"))["migliora"]
    analisi = BD.analizza(esec, ["m"], "grande")
    assert analisi["aggregato"]["m | verice"]["recall"] == 100.0
    assert analisi["confronti"][0]["tipo"] == "principale"


def test_finestra_del_nudo_basta_per_i_casi_lunghi():
    for cd in G.genera_serie("sviluppo"):
        f = BD.finestra_nudo(cd.caso)
        assert BD.ABD.FINESTRA_BENCH <= f <= BD.FINESTRA_MAX
        caratteri = sum(len(BD.estrai_con_righe(n, b)) for n, b in cd.caso.file_bytes.items())
        # Stima prudente (misurati circa 4,1 caratteri per token): il prompt più l'uscita entrano nella finestra.
        assert caratteri / BD.CARATTERI_PER_TOKEN + BD.MAX_TOKEN_NUDO < f
        assert BD.MAX_TOKEN_NUDO >= 8192


def _finti(monkeypatch, chiamate: list):
    monkeypatch.setattr(G, "SEMI", {"sviluppo": (1, 2), "prova": (101, 102)})
    monkeypatch.setattr(BD, "impronte_pesi", lambda url, modelli: {m: "sha256:finto" for m in modelli})
    monkeypatch.setattr(BD.ABD, "scarica_modello", lambda *a, **k: None)
    monkeypatch.setattr(BD.ABD, "_hardware_pubblico", lambda: {"os": "test"})
    monkeypatch.setattr(BD.ABD, "_commit_corrente", lambda: "abc1234")

    def nudo(motore, modello, caso, *, valutatore, finestra, estrai, prompt_sistema, max_token):
        assert estrai is BD.estrai_con_righe and prompt_sistema == BD.PROMPT_NUDO
        assert max_token == BD.MAX_TOKEN_NUDO
        chiamate.append(("nudo", modello, caso.id))
        return {"tempo_s": 0.1, "finestra": finestra, "prompt_tokens": 100,
                "metriche": valutatore("nessun rilievo", caso)}

    def verice(motore, modello, caso, cartella, *, valutatore):
        chiamate.append(("verice", modello, caso.id))
        return {"tempo_s": 0.2, "stato_regia": "verificato", "metriche": valutatore("", caso)}

    monkeypatch.setattr(BD.ABD, "esegui_braccio_nudo", nudo)
    monkeypatch.setattr(BD.ABD, "esegui_braccio_verice", verice)


def test_ripresa_dal_jsonl_e_report(monkeypatch, tmp_path):
    chiamate: list = []
    _finti(monkeypatch, chiamate)
    kw = dict(url="http://127.0.0.1:9", cartella_uscita=tmp_path / "out", cartella_tmp=tmp_path / "tmp",
              riferimento="grande", file_impronte=tmp_path / "impronte.json")
    BD.esegui_serie("sviluppo", ["piccolo", "grande"], **kw)
    assert len(chiamate) == 2 * 2 * 2
    BD.esegui_serie("sviluppo", ["piccolo", "grande"], **kw)
    assert len(chiamate) == 8  # niente da rifare
    righe = (tmp_path / "out" / "esecuzioni.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(righe) == 8 and all(json.loads(r)["impronta_pesi"] == "sha256:finto" for r in righe)
    report = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert "Serie di sviluppo" in report and "Confronti appaiati" in report
    dati = json.loads((tmp_path / "out" / "risultati.json").read_text(encoding="utf-8"))
    assert dati["aggregato"]["piccolo | nudo"]["errori_trovati"] == 0
    assert {c["tipo"] for c in dati["confronti"]} == {"principale", "secondario"}


def test_la_prova_parte_solo_se_congelata_e_identica(monkeypatch, tmp_path):
    chiamate: list = []
    _finti(monkeypatch, chiamate)
    imp = tmp_path / "impronte.json"
    kw = dict(url="http://127.0.0.1:9", cartella_uscita=tmp_path / "out", cartella_tmp=tmp_path / "tmp",
              riferimento="grande", file_impronte=imp)
    with pytest.raises(SystemExit, match="non è congelata"):
        BD.esegui_serie("prova", ["piccolo"], **kw)
    BD.congela(imp)
    assert json.loads(imp.read_text(encoding="utf-8"))["prova"] == G.impronta(G.genera_serie("prova"))
    BD.esegui_serie("prova", ["piccolo"], **kw)
    assert len(chiamate) == 2 * 2
    monkeypatch.setattr(G, "SEMI", {"sviluppo": (1, 2), "prova": (103, 104)})
    with pytest.raises(SystemExit, match="non coincidono"):
        BD.esegui_serie("prova", ["piccolo"], **kw | {"cartella_uscita": tmp_path / "altro"})


def test_un_jsonl_di_altri_casi_non_si_mescola(monkeypatch, tmp_path):
    chiamate: list = []
    _finti(monkeypatch, chiamate)
    out = tmp_path / "out"
    out.mkdir()
    (out / "esecuzioni.jsonl").write_text(json.dumps({"impronta_casi": "altro", "modello": "piccolo",
                                                      "caso": "x", "braccio": "nudo"}) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="casi diversi"):
        BD.esegui_serie("sviluppo", ["piccolo"], url="http://127.0.0.1:9", cartella_uscita=out,
                        cartella_tmp=tmp_path / "tmp", riferimento="grande", file_impronte=tmp_path / "i.json")


def test_l_analisi_rivaluta_i_testi_e_ignora_il_nudo_di_versioni_vecchie(monkeypatch, tmp_path):
    chiamate: list = []
    _finti(monkeypatch, chiamate)
    kw = dict(url="http://127.0.0.1:9", cartella_uscita=tmp_path / "out", cartella_tmp=tmp_path / "tmp",
              riferimento="grande", file_impronte=tmp_path / "i.json")
    cd = G.genera_serie("sviluppo")[0]
    imp = G.impronta(G.genera_serie("sviluppo"))
    e = next(v for v in cd.verita if v.attesa == "errore" and not v.re_valore_giusto and not v.richiede_deroga)
    (tmp_path / "out").mkdir()
    vecchio = {"modello": "piccolo", "caso": cd.caso.id, "braccio": "nudo", "impronta_casi": imp,
               "fascia": cd.fascia, "testo": f"- Errore: {e.controllo} ({e.id_controllo}) sbagliato.",
               "metriche": {"esiti": []}}
    verice = dict(vecchio, braccio="verice", stato_regia="verificato")
    (tmp_path / "out" / "esecuzioni.jsonl").write_text(
        json.dumps(vecchio) + "\n" + json.dumps(verice) + "\n", encoding="utf-8")
    dati = BD.esegui_serie("sviluppo", ["piccolo"], **kw)
    # Il nudo vecchio (senza versione) si rifà; il Verice salvato no, ma si rivaluta dal testo.
    assert ("nudo", "piccolo", cd.caso.id) in chiamate and ("verice", "piccolo", cd.caso.id) not in chiamate
    assert dati["aggregato"]["piccolo | verice"]["errori_trovati"] == 1
    assert dati["aggregato"]["piccolo | nudo"]["errori_trovati"] == 0


def test_voci_contraddittorie_e_titoli_con_il_blocco_che_segue(caso):
    c = next(x for x in caso.verita if x.attesa == "corretta")
    e = next(x for x in caso.verita if x.re_valore_giusto)
    giusto = _valore_giusto(e, caso)
    nome = f"{c.controllo} ({c.id_controllo})"
    esiti = lambda t: {x["id"]: x["esito"] for x in G.valuta_affermazioni(t, caso.verita)["esiti"]}
    # Etichetta di errore, ma dice che il valore va bene: contraddittoria, non un falso positivo.
    assert esiti(f"- **Errore:** {nome}: la policy conferma questi valori. Coerente.")[c.id] == "segnalazione_debole"
    assert esiti(f"- Errore: {nome}: 2 ore, che equivale a 120 minuti, quindi il valore è corretto.")[c.id] \
        == "segnalazione_debole"
    assert esiti(f"- Errore: {nome}: il valore non è corretto.")[c.id] == "falso_positivo"
    assert esiti(f"- **Errore: {nome} — Frequenza errata.** Nessuna contraddizione su questo punto.")[c.id] \
        == "segnalazione_debole"
    # «il valore corretto è …» in un rilievo d'errore non lo annulla.
    assert esiti(f"- **Errore.** {e.controllo} ({e.id_controllo}): sbagliato, il valore corretto è {giusto}.")[e.id] \
        == "trovato"
    # Titolo con il controllo, spiegazione nel paragrafo dopo.
    assert esiti(f"### Errore: {nome}\n\nLa bozza riporta il valore, che coincide con la policy.")[c.id] \
        == "segnalazione_debole"
    assert esiti(f"### Errore: {nome}\n\nLa bozza riporta un valore sbagliato.")[c.id] == "falso_positivo"
    # I titoli di sezione di Verice non si attaccano al giudizio, che resta diviso in frasi.
    giudizio = f"### 1. Soglie operative dei controlli — presente\n\nLa sezione è chiara. {nome} è errato."
    assert esiti(giudizio)[c.id] == "falso_positivo"
