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
    monkeypatch.setattr(BD, "precarica", lambda motore, modello: chiamate.append(("precarica", modello)) or 1.0)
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
    assert [c for c in chiamate if c[0] == "precarica"] == [("precarica", "piccolo"), ("precarica", "grande")]
    chiamate[:] = [c for c in chiamate if c[0] != "precarica"]
    assert len(chiamate) == 2 * 2 * 2
    BD.esegui_serie("sviluppo", ["piccolo", "grande"], **kw)
    assert len(chiamate) == 8  # niente da rifare, nemmeno il caricamento dei modelli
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
    assert len([c for c in chiamate if c[0] != "precarica"]) == 2 * 2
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


# ---------- Fase 7c: estratto per righe, braccio «verice_prima», prova2 ----------

def _prompt_sezioni(cd: G.CasoDuro, tmp_path: Path) -> dict[str, str]:
    """La parte «Blocchi strutturati» del prompt vero di ogni sezione di «Revisiona bozza», senza modelli."""
    import re
    import threading

    from verice.vestiti.grc import rapporto as RP

    cartella = BD.ABD.materializza_casi([cd.caso], tmp_path)[cd.caso.id]
    pagine, docs, bozza = {}, {}, ""
    for nome in cd.caso.file_bytes:
        md = RP.in_markdown(cartella / nome, threading.Event(), includi_struttura=True)[0].replace("\r\n", "\n")
        if nome == cd.caso.bozza_file:
            bozza = md
        else:
            docs[nome] = md
            pagine |= RP.in_pagine(nome, md)
    prompt: dict[str, str] = {}

    def chiama(sistema, utente, schema=None):
        titolo = re.search(r"Revisione della sezione \d+: «(.+?)»", utente).group(1)
        prompt[titolo] = utente.split("Blocchi strutturati del prodotto", 1)[-1]
        return {"testo": json.dumps({"rilievi": [], "giudizio": "Coerente."}), "token_in": 10, "token_out": 5}

    BD.ABD.RFA.RevisoreBozza(chiama, pagine, cd.caso.bozza_file, bozza, cd.caso.metodologia, cd.caso.sistema,
                             cd.caso.ambito, documenti_testo=docs, max_chiamate_verifica=0).esegui()
    return prompt


def riga_del_catalogo(id_controllo: str, testo: str) -> bool:
    """La riga del controllo nel catalogo in vigore (6 colonne), non quella del foglio degli stati (3 colonne)."""
    return any(r.startswith(f"| {id_controllo} |") and r.count("|") >= 7 for r in testo.splitlines())


def test_caso_lungo_ogni_sezione_vede_le_righe_delle_sue_frasi(tmp_path, monkeypatch):
    cd = G.genera_caso(4, "lunga")
    frasi = [v for v in cd.verita if v.id_controllo]
    oltre = [v for v in frasi if v.caratteri_prima > G.SOGLIA_CARATTERI_TABELLA]
    assert oltre  # il caso ha frasi la cui riga sta oltre il taglio
    dopo = _prompt_sezioni(cd, tmp_path / "dopo")
    assert [v.id_controllo for v in frasi if not riga_del_catalogo(v.id_controllo, dopo[v.sezione])] == []
    monkeypatch.setattr(BD.DM, "ESTRATTO_TABELLE_PER_RIGHE", False)
    prima = _prompt_sezioni(cd, tmp_path / "prima")
    assert [v for v in oltre if not riga_del_catalogo(v.id_controllo, prima[v.sezione])]  # prima mancavano


def test_verice_prima_solo_sui_casi_lunghi_e_interruttori_ripristinati(monkeypatch, tmp_path):
    chiamate: list = []
    _finti(monkeypatch, chiamate)
    visti: list = []

    def verice(motore, modello, caso, cartella, *, valutatore):
        visti.append((caso.id, BD.DM.ESTRATTO_TABELLE_PER_RIGHE, BD.ABD.RFA.RevisoreBozza.CONTROLLO_ASSENZE))
        if not BD.DM.ESTRATTO_TABELLE_PER_RIGHE:
            raise RuntimeError("Ollama caduto")
        return {"tempo_s": 0.2, "stato_regia": "verificato", "assenze_smentite": 3, "metriche": valutatore("", caso)}

    monkeypatch.setattr(BD.ABD, "esegui_braccio_verice", verice)
    kw = dict(url="http://127.0.0.1:9", cartella_uscita=tmp_path / "out", cartella_tmp=tmp_path / "tmp",
              riferimento="grande", file_impronte=tmp_path / "i.json")
    casi = G.genera_serie("sviluppo")
    BD.esegui_serie("sviluppo", ["piccolo"], bracci=["verice", "verice_prima"], **kw)
    lunghi = [cd.caso.id for cd in casi if cd.fascia == "lunga"]
    # Il braccio «prima» cade due volte per caso: un secondo tentativo, poi il record caduto.
    assert [v for v in visti if not v[1]] == [(c, False, False) for c in lunghi for _ in range(BD.TENTATIVI)]
    assert all(v[1] and v[2] for v in visti if v[1])
    # Ripristinati anche se il braccio «prima» è caduto con un'eccezione.
    assert BD.DM.ESTRATTO_TABELLE_PER_RIGHE is True and BD.ABD.RFA.RevisoreBozza.CONTROLLO_ASSENZE is True
    righe = [json.loads(r) for r in (tmp_path / "out" / "esecuzioni.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {(r["caso"], r["braccio"]) for r in righe} == (
        {(cd.caso.id, "verice") for cd in casi} | {(c, "verice_prima") for c in lunghi})
    assert all(r["errore"] and r["tentativi"] == 2 for r in righe if r["braccio"] == "verice_prima")
    assert all(r["assenze_smentite"] == 3 for r in righe if r["braccio"] == "verice")
    # --fasce restringe i casi; la prova della 7b senza --bracci resta nudo + verice.
    assert BD.BRACCI_PREDEFINITI.get("prova", BD.BRACCI_BASE) == ("nudo", "verice")
    assert BD.BRACCI_PREDEFINITI["prova2"] == ("nudo", "verice", "verice_prima")


def test_fasce_restringe_i_casi(monkeypatch, tmp_path):
    chiamate: list = []
    _finti(monkeypatch, chiamate)
    BD.esegui_serie("sviluppo", ["piccolo"], url="http://127.0.0.1:9", cartella_uscita=tmp_path / "out",
                    cartella_tmp=tmp_path / "tmp", riferimento="grande", file_impronte=tmp_path / "i.json",
                    bracci=["verice"], fasce=["lunga"])
    lunghi = {cd.caso.id for cd in G.genera_serie("sviluppo") if cd.fascia == "lunga"}
    assert {c[2] for c in chiamate if c[0] != "precarica"} == lunghi


def test_congela_aggiunge_senza_riscrivere_e_si_ferma_sulle_impronte_diverse(monkeypatch, tmp_path):
    monkeypatch.setattr(G, "SEMI", {"sviluppo": (1, 2), "prova": (101, 102)})
    monkeypatch.setattr(BD.ABD, "_commit_corrente", lambda: "abc1234")
    imp = tmp_path / "impronte.json"
    primo = BD.congela(imp)
    assert set(primo) >= {"versione_generatore", "data_utc", "commit", "sviluppo", "prova"}
    monkeypatch.setattr(G, "SEMI", {"sviluppo": (1, 2), "prova": (101, 102), "prova2": (201, 202)})
    monkeypatch.setattr(BD.ABD, "_commit_corrente", lambda: "def5678")
    secondo = BD.congela(imp)
    letto = json.loads(imp.read_text(encoding="utf-8"))
    assert letto == secondo
    assert {k: letto[k] for k in primo} == primo  # niente riscritto, data e commit compresi
    assert letto["prova2"] == G.impronta(G.genera_serie("prova2"))
    assert letto["aggiunte"]["prova2"]["commit"] == "def5678"
    assert BD.controlla_impronte("prova2", G.genera_serie("prova2"), imp) == letto["prova2"]
    # Un'impronta già scritta che non coincide: si ferma e non scrive niente.
    letto["prova"] = "0" * 64
    imp.write_text(json.dumps(letto), encoding="utf-8")
    prima = imp.read_text(encoding="utf-8")
    with pytest.raises(SystemExit, match="impronte diverse"):
        BD.congela(imp)
    assert imp.read_text(encoding="utf-8") == prima


def test_prova2_parte_solo_se_congelata(monkeypatch, tmp_path):
    monkeypatch.setattr(G, "SEMI", {"sviluppo": (1, 2), "prova": (101, 102), "prova2": (201, 202)})
    imp = tmp_path / "impronte.json"
    imp.write_text(json.dumps({"versione_generatore": G.VERSIONE_GENERATORE, "prova": "x"}), encoding="utf-8")
    with pytest.raises(SystemExit, match="«prova2» non è congelata"):
        BD.controlla_impronte("prova2", G.genera_serie("prova2"), imp)


def test_confronto_verice_dopo_contro_prima_e_report():
    errori = [{"id": f"F{i:02d}", "tipo": "E1", "attesa": "errore", "esito": "trovato"} for i in range(5)]
    corrette_prima = [{"id": f"F{10 + i}", "tipo": "C1", "attesa": "corretta",
                       "esito": "falso_positivo" if i < 8 else "ok"} for i in range(12)]
    corrette_dopo = [dict(c, esito="ok") for c in corrette_prima]
    oltre = {("d1", f"F{10 + i}") for i in range(6)}
    dopo = _rec("m", "verice", "d1", errori + corrette_dopo) | {"fascia": "lunga", "assenze_smentite": 4,
                                                               "assenze_annotate": 1}
    prima = _rec("m", "verice_prima", "d1", errori + corrette_prima) | {"fascia": "lunga"}
    nudo = _rec("m", "nudo", "d1", errori + corrette_prima) | {"fascia": "lunga"}
    c = BD.confronta_correzione([dopo, prima], "m", oltre)
    assert (c["falsi_positivi"]["a"], c["falsi_positivi"]["b"]) == (0, 8) and c["falsi_positivi"]["p"] < 0.05
    assert c["fp_oltre_soglia"] == {"frasi": 6, "dopo": 0, "prima": 6}
    assert c["fp_entro_soglia"] == {"frasi": 6, "dopo": 0, "prima": 2}
    assert c["assenze_smentite_dopo"] == 4 and c["assenze_annotate_dopo"] == 1 and c["funziona"]
    # Meno falsi positivi ma 2 errori su 5 persi: -40 punti, oltre i 5 ammessi.
    dopo_peggio = dict(dopo, metriche={"esiti": [dict(e, esito="mancato") if i < 2 else e
                                                 for i, e in enumerate(errori)] + corrette_dopo})
    assert not BD.confronta_correzione([dopo_peggio, prima], "m", oltre)["funziona"]
    analisi = BD.analizza([dopo, prima, nudo], ["m"], "grande", oltre_soglia=oltre)
    assert [x["modello"] for x in analisi["correzione_7c"]] == ["m"]
    assert "m | verice_prima" in analisi["aggregato"]
    dati = {"serie": "prova2", "data_utc": "x", "commit": "abc", "versione_generatore": 1, "impronta_casi": "i",
            "hardware": {}, "impronte_pesi": {"m": "sha256:1"}, "casi": [], **analisi}
    report = BD.genera_report(dati)
    assert "## Fase 7c: Verice dopo contro Verice prima" in report and "Serie di sviluppo" not in report
    assert "| `m` | 0/8 su 12 (0/8) |" in report and "| sì |" in report
    # Senza nudo (sviluppo della 7c) niente confronto principale con esito «no» inventato.
    assert BD.analizza([dopo, prima], ["m"], "grande")["confronti"] == []


# ---------- Esecuzioni cadute, secondo tentativo, ripresa (prima di prova2) ----------

def test_un_braccio_caduto_esce_dai_confronti_e_dalle_metriche():
    errori = [{"id": f"F{i:02d}", "tipo": "E1", "attesa": "errore", "esito": "trovato"} for i in range(3)]
    mancati = [dict(e, esito="mancato") for e in errori]
    esec = [_rec("m", "verice", "d1", errori), _rec("m", "nudo", "d1", mancati),
            _rec("m", "verice", "d2", errori),
            # Il nudo di d2 è caduto: il benchmark gli dà un'uscita vuota, che non è una risposta del modello.
            _rec("m", "nudo", "d2", mancati) | {"errore": "RuntimeError: ReadTimeout"}]
    c = BD.confronta(esec, ("m", "verice"), ("m", "nudo"))
    assert c["errori"]["frasi"] == 3 and c["errori"]["solo_a"] == 3
    assert c["casi_esclusi"] == ["d2: m nudo"]
    analisi = BD.analizza(esec, ["m"], "grande")
    nudo = analisi["aggregato"]["m | nudo"]
    assert nudo["errori_totali"] == 3 and nudo["errori_esecuzione"] == 1 and nudo["esecuzioni"] == 2
    dati = {"serie": "prova2", "data_utc": "x", "commit": "abc", "versione_generatore": 1, "impronta_casi": "i",
            "hardware": {}, "impronte_pesi": {"m": "sha256:1"}, "casi": [], **analisi}
    report = BD.genera_report(dati)
    assert "Esclusi dai confronti appaiati" in report and "d2: m nudo" in report
    assert "1 esecuzione caduta" in report


def test_ultimi_record_preferisce_la_cella_rifatta():
    caduto = {"modello": "m", "caso": "d1", "braccio": "verice", "errore": "x", "n": 1}
    rifatto = dict(caduto, errore="", n=2)
    altro = {"modello": "m", "caso": "d2", "braccio": "verice", "errore": "", "n": 3}
    assert [r["n"] for r in BD.ultimi_record([caduto, rifatto, altro])] == [2, 3]
    # Un caduto scritto dopo non cancella una cella riuscita.
    assert [r["n"] for r in BD.ultimi_record([rifatto, caduto])] == [2]
    assert [r["n"] for r in BD.ultimi_record([caduto])] == [1]


def test_secondo_tentativo_e_ripresa_della_cella_caduta(monkeypatch, tmp_path):
    chiamate: list = []
    _finti(monkeypatch, chiamate)
    cadute = {"conta": 0, "sempre": set()}
    casi = G.genera_serie("sviluppo")

    def verice(motore, modello, caso, cartella, *, valutatore):
        chiamate.append(("verice", modello, caso.id))
        if caso.id in cadute["sempre"] or (caso.id == casi[0].caso.id and cadute["conta"] == 0):
            cadute["conta"] += 1
            raise RuntimeError("server del modello: ReadTimeout")
        return {"tempo_s": 0.2, "stato_regia": "verificato", "metriche": valutatore("", caso)}

    monkeypatch.setattr(BD.ABD, "esegui_braccio_verice", verice)
    cadute["sempre"] = {casi[1].caso.id}
    kw = dict(url="http://127.0.0.1:9", cartella_uscita=tmp_path / "out", cartella_tmp=tmp_path / "tmp",
              riferimento="grande", file_impronte=tmp_path / "i.json", bracci=["verice"])
    dati = BD.esegui_serie("sviluppo", ["piccolo"], **kw)
    jsonl = tmp_path / "out" / "esecuzioni.jsonl"
    righe = {r["caso"]: r for r in map(json.loads, jsonl.read_text(encoding="utf-8").splitlines())}
    primo, secondo = righe[casi[0].caso.id], righe[casi[1].caso.id]
    assert primo["errore"] == "" and primo["tentativi"] == 2 and "ReadTimeout" in primo["errore_primo_tentativo"]
    assert secondo["errore"] and secondo["tentativi"] == 2
    assert dati["aggregato"]["piccolo | verice"]["errori_esecuzione"] == 1
    # Rilanciando, solo la cella caduta si rifà (con il caricamento del modello) e l'analisi usa quella rifatta.
    cadute["sempre"] = set()
    chiamate.clear()
    dati = BD.esegui_serie("sviluppo", ["piccolo"], **kw)
    assert chiamate == [("precarica", "piccolo"), ("verice", "piccolo", casi[1].caso.id)]
    assert len(jsonl.read_text(encoding="utf-8").splitlines()) == 3  # il caduto resta nel file
    a = dati["aggregato"]["piccolo | verice"]
    assert a["errori_esecuzione"] == 0 and a["esecuzioni"] == 2


def test_precarica_usa_la_finestra_di_verice_e_non_ferma_la_serie(monkeypatch):
    visti: list = []

    def chat(motore, modello, messaggi, **kw):
        visti.append(kw)
        return "ok", {}

    monkeypatch.setattr(BD.ABD, "chat_completa", chat)
    assert BD.precarica(object(), "m") is not None
    assert visti[0]["finestra"] == visti[0]["tetto_finestra"] == BD.ABD.FINESTRA_BENCH
    assert visti[0]["max_token"] == 1 and visti[0]["timeout"] == BD.TIMEOUT_PRECARICA_S

    def cade(*a, **k):
        raise RuntimeError("Ollama spento")

    monkeypatch.setattr(BD.ABD, "chat_completa", cade)
    assert BD.precarica(object(), "m") is None


def test_prova2_lunghi_bracci_modelli_e_congelamento(monkeypatch, tmp_path):
    assert G.fasce("prova2_lunghi") == ["lunga"] * len(G.SEMI["prova2_lunghi"])
    assert BD.BRACCI_PREDEFINITI["prova2_lunghi"] == ("verice", "verice_prima")
    visti: dict = {}
    monkeypatch.setattr(BD, "esegui_serie", lambda serie, modelli, **kw: visti.update(serie=serie, modelli=modelli))
    BD.main(["--serie", "prova2_lunghi"])
    assert visti == {"serie": "prova2_lunghi", "modelli": ["qwen3.5:9b", "qwen4:35b-a3b-q4_K_M"]}
    BD.main(["--serie", "prova2"])
    assert visti["modelli"] == list(BD.MODELLI_PREDEFINITI)
    monkeypatch.setattr(G, "SEMI", {"prova2_lunghi": (213,)})
    imp = tmp_path / "impronte.json"
    imp.write_text(json.dumps({"versione_generatore": G.VERSIONE_GENERATORE}), encoding="utf-8")
    with pytest.raises(SystemExit, match="«prova2_lunghi» non è congelata"):
        BD.controlla_impronte("prova2_lunghi", G.genera_serie("prova2_lunghi"), imp)


def test_correzione_7c_unisce_i_casi_lunghi_di_due_serie(monkeypatch, tmp_path):
    monkeypatch.setattr(G, "SEMI", {"sviluppo": (1, 2), "prova": (101, 102), "prova2": (201, 202),
                                    "prova2_lunghi": (213,)})
    monkeypatch.setattr(BD.ABD, "_commit_corrente", lambda: "abc1234")
    imp = tmp_path / "impronte.json"
    cartelle = [tmp_path / "prova2", tmp_path / "prova2_lunghi"]
    with pytest.raises(SystemExit, match="non è congelata"):
        BD.correzione_7c_unita(["prova2", "prova2_lunghi"], cartelle, imp)
    BD.congela(imp)
    corrette = 0
    for serie, cartella in zip(("prova2", "prova2_lunghi"), cartelle):
        casi = G.genera_serie(serie)
        impronta = G.impronta(casi)
        righe = []
        for cd in casi:
            if cd.fascia != "lunga":
                continue
            corrette += sum(v.attesa == "corretta" for v in cd.verita)
            base = {"modello": "m", "caso": cd.caso.id, "fascia": "lunga", "impronta_casi": impronta,
                    "errore": "", "metriche": {"esiti": []}}
            righe += [dict(base, braccio="verice_prima", errore="ReadTimeout", testo=""),  # rifatto dopo
                      dict(base, braccio="verice", testo=_uscita_perfetta(cd)),
                      dict(base, braccio="verice_prima", testo=_uscita_perfetta(cd, tutto_errore=True)),
                      dict(base, braccio="nudo", testo="")]
        cartella.mkdir()
        (cartella / "esecuzioni.jsonl").write_text("".join(json.dumps(r) + "\n" for r in righe), encoding="utf-8")
    dati = BD.correzione_7c_unita(["prova2", "prova2_lunghi"], cartelle, imp)
    assert [f["casi_lunghi"] for f in dati["fonti"]] == [1, 1]
    (c,) = dati["correzione_7c"]
    assert c["modello"] == "m" and c["casi_esclusi"] == []
    assert c["falsi_positivi"]["frasi"] == corrette and c["falsi_positivi"]["solo_b"] == corrette
    assert c["errori"]["a"] == c["errori"]["b"] and c["funziona"]
    md = BD.scrivi_correzione_7c(dati, tmp_path / "uscita")
    testo = md.read_text(encoding="utf-8")
    assert "prova2_lunghi" in testo and "| `m` |" in testo and "| sì |" in testo
    assert json.loads((tmp_path / "uscita" / "correzione_7c.json").read_text(encoding="utf-8"))["fonti"]


# ---------- Fase 7d: braccio «verice_7c», risposte condivise, regola ----------

def _coppia_finta(monkeypatch, chiamate, cadi=lambda: False):
    """Un braccio Verice finto che fa due chiamate vere al modello (finto): una uguale nei due bracci, una solo 7c."""
    _finti(monkeypatch, chiamate)
    server: list = []

    def chiamante(motore, modello, annulla, **kw):
        def chiama(sistema, utente, schema=None):
            server.append(utente)
            return {"testo": f"risposta {len(server)}", "secondi": 10.0}
        return chiama

    monkeypatch.setattr(BD.ABD.RP, "chiamante", chiamante)

    def verice(motore, modello, caso, cartella, *, valutatore):
        acceso = BD.VA.GIUDICE_TABELLARE
        assert acceso == BD.ABD.RFA.RevisoreBozza.ARBITRATO
        chiamate.append(("verice" if acceso else "verice_7c", modello, caso.id))
        if acceso and cadi():
            raise RuntimeError("caduto")
        chiama = BD.ABD.RP.chiamante(motore, modello, None)
        r = [chiama("s", f"sezione {caso.id}")] + ([] if acceso else [chiama("s", f"frase {caso.id}")])
        return {"tempo_s": 0.1, "stato_regia": "verificato", "chiamate": len(r), "verificate_giudice": int(acceso),
                "affermazioni_verificabili": 1, "metriche": valutatore(r[0]["testo"], caso)}

    monkeypatch.setattr(BD.ABD, "esegui_braccio_verice", verice)
    return server


def test_coppia_7d_stesse_risposte_e_ripresa_insieme(monkeypatch, tmp_path):
    chiamate: list = []
    guasto = {"attivo": True}
    server = _coppia_finta(monkeypatch, chiamate, lambda: guasto["attivo"])
    originale = BD.ABD.RP.chiamante
    kw = dict(url="http://127.0.0.1:9", cartella_uscita=tmp_path / "out", cartella_tmp=tmp_path / "tmp",
              riferimento="piccolo", file_impronte=tmp_path / "i.json", bracci=list(BD.COPPIA_7D))
    BD.esegui_serie("sviluppo", ["piccolo"], **kw)  # «verice» cade in ogni caso
    assert BD.VA.GIUDICE_TABELLARE is True and BD.ABD.RFA.RevisoreBozza.ARBITRATO is True
    assert BD.ABD.RP.chiamante is originale
    guasto["attivo"], chiamate[:], server[:] = False, [], []
    dati = BD.esegui_serie("sviluppo", ["piccolo"], **kw)
    fatti = [c[0] for c in chiamate if c[0] != "precarica"]
    assert fatti == ["verice_7c", "verice"] * 2  # manca solo «verice», ma si rifà la coppia
    assert len(server) == 4  # due per caso: la chiamata comune non si ripete
    ultimi = BD.ultimi_record(BD.leggi_jsonl(tmp_path / "out" / "esecuzioni.jsonl"))
    per = {(r["caso"], r["braccio"]): r for r in ultimi}
    for caso in {r["caso"] for r in ultimi}:
        a, b = per[caso, "verice"], per[caso, "verice_7c"]
        assert a["testo"] == b["testo"] and not a["errore"]
        assert (a["chiamate_riusate"], b["chiamate_riusate"]) == (1, 0)
        assert a["tempo_s"] == pytest.approx(10.1) and a["tempo_orologio_s"] == 0.1
    (f,) = dati["fase_7d"]
    assert (f["chiamate_dopo"], f["chiamate_prima"], f["giudice"], f["verificabili"]) == (2, 4, 2, 2)
    chiamate[:] = []
    BD.esegui_serie("sviluppo", ["piccolo"], **kw)
    assert chiamate == []


def test_una_chiamata_caduta_non_si_conserva(monkeypatch):
    esiti = [RuntimeError("giù"), {"testo": "ok", "secondi": 2.0}]

    def chiamante(*a, **k):
        def chiama(s, u, schema=None):
            x = esiti.pop(0)
            if isinstance(x, Exception):
                raise x
            return x
        return chiama

    monkeypatch.setattr(BD.ABD.RP, "chiamante", chiamante)
    memoria, conto = {}, {}
    with BD.risposte_condivise(memoria, conto):
        chiama = BD.ABD.RP.chiamante(None, "m", None)
        with pytest.raises(RuntimeError):
            chiama("s", "u")
        r = chiama("s", "u")
        r["testo"] = "cambiato da chi la usa"
        assert chiama("s", "u")["testo"] == "ok" and conto == {"riusate": 1, "riusati_s": 2.0}


def test_la_sezione_dei_ritirati_non_si_valuta():
    cd = G.genera_caso(1, "media")
    v = next(x for x in cd.verita if x.tipo == "C1")
    rilievo = f"- **Errore.** {v.controllo} ({v.id_controllo}): il valore è errato."
    coda = f"\n## {BD.ABD.RFA.TITOLO_RITIRATI}\n\n{rilievo}\n\n## Copertura e avvisi\n\n- avviso\n"

    def esito(testo):
        return {e["id"]: e["esito"] for e in G.valuta_affermazioni(BD.testo_valutabile(testo), cd.verita)["esiti"]}[v.id]

    assert esito(rilievo + "\n") == "falso_positivo"
    assert esito("## Revisione\n\nNessun rilievo.\n" + coda) == "ok"
    assert esito(rilievo + "\n" + coda) == "falso_positivo"
    assert BD.testo_valutabile("x" + coda) == "x\n## Copertura e avvisi\n\n- avviso\n"
    assert BD.testo_valutabile("rapporto di prima\n## Altro\n") == "rapporto di prima\n## Altro\n"


def test_regola_7d_le_quattro_condizioni():
    cd = G.genera_caso(1, "media")
    sbagliata = next(v for v in cd.verita if v.attesa == "errore")
    giusta = next(v for v in cd.verita if v.tipo == "C1")

    def rec(braccio, corrette, errori, ritirati=()):
        esiti = [{"id": f"C{i}", "tipo": "C1", "attesa": "corretta", "esito": e} for i, e in enumerate(corrette)]
        esiti += [{"id": f"E{i}", "tipo": "E1", "attesa": "errore", "esito": e} for i, e in enumerate(errori)]
        return {"modello": "m", "caso": cd.caso.id, "braccio": braccio, "errore": "", "metriche": {"esiti": esiti},
                "arbitrato": {"ritirati": [{"frasi": [v.frase], "problema": "x", "sezione": "s"} for v in ritirati],
                              "declassati": []}}

    prima = rec("verice_7c", ["falso_positivo"] * 8 + ["ok"] * 4, ["trovato"] * 10)

    def regola(dopo):
        return BD.confronta_7d([prima, dopo], "m", {cd.caso.id: cd.verita})

    buono = regola(rec("verice", ["ok"] * 12, ["trovato"] * 10, [giusta] * 8))
    assert buono["funziona"] and buono["falsi_positivi"]["p"] < 0.05 and buono["ritirati"] == 8
    solo_etichetta = regola(rec("verice", ["segnalazione_debole"] * 8 + ["ok"] * 4, ["trovato"] * 10))
    assert solo_etichetta["condizioni"] == {"falsi_positivi": True, "errori": True, "segnalazioni": False, "arbitrato": True}
    assert not regola(rec("verice", ["ok"] * 12, ["trovato"] * 9 + ["mancato"]))["condizioni"]["errori"]
    assert regola(rec("verice", ["ok"] * 12, ["trovato"] * 10, [sbagliata]))["funziona"]
    due = regola(rec("verice", ["ok"] * 12, ["trovato"] * 10, [sbagliata] * 2))
    assert not due["condizioni"]["arbitrato"] and not due["funziona"]
    assert "no (arbitrato)" in "\n".join(BD._righe_fase_7d([{"modello": "m"} | due]))


def test_prova3_e_impronte_delle_serie_gia_congelate():
    assert BD.BRACCI_PREDEFINITI["prova3"] == ("nudo", "verice_7c", "verice")
    assert len(G.SEMI["prova3"]) == 24 and G.fasce("prova3").count("lunga") == 12
    assert BD.BRACCI_PREDEFINITI["prova3_extra"] == BD.COPPIA_7D
    assert BD.MODELLI_PREDEFINITI_SERIE["prova3_extra"] == BD.MODELLI_REGOLA_7D
    assert len(G.SEMI["prova3_extra"]) == 24 and G.fasce("prova3_extra").count("lunga") == 12
    tutti = [s for v in G.SEMI.values() for s in v]
    assert len(tutti) == len(set(tutti))  # nessun seme in due serie


def test_fase_7d_su_due_serie_insieme_ed_esito_solo_se_complete(monkeypatch, tmp_path):
    monkeypatch.setattr(G, "SEMI", {"prova3": (301, 302), "prova3_extra": (325, 326)})
    monkeypatch.setattr(BD.ABD, "_commit_corrente", lambda: "abc1234")
    imp = tmp_path / "i.json"
    BD.congela(imp)
    piccolo, medio, grande = (*BD.MODELLI_REGOLA_7D, BD.RIFERIMENTO_PREDEFINITO)
    cartelle = [tmp_path / "prova3", tmp_path / "prova3_extra"]

    def scrivi(salta=()):
        for serie, cartella in zip(G.SEMI, cartelle):
            casi = G.genera_serie(serie)
            righe = []
            for cd in casi:
                giuste = [v for v in cd.verita if v.attesa == "corretta"]
                falsi = "\n".join(f"- **Errore.** {v.controllo}: il valore è errato." for v in giuste)
                for m in (piccolo, medio, grande) if serie == "prova3" else (piccolo, medio):
                    for b in BD.COPPIA_7D:
                        if (m, cd.caso.id, b) not in salta:
                            righe.append({"modello": m, "caso": cd.caso.id, "braccio": b, "errore": "",
                                          "impronta_casi": G.impronta(casi), "testo": falsi if b == "verice_7c" else ""})
            cartella.mkdir(exist_ok=True)
            (cartella / "esecuzioni.jsonl").write_text("\n".join(map(json.dumps, righe)) + "\n", encoding="utf-8")

    def esegui():
        dati = BD.fase_7d_unita(["prova3", "prova3_extra"], cartelle, imp)
        return {r["modello"]: r for r in dati["fase_7d"]}, BD.scrivi_fase_7d(dati, tmp_path / "u").read_text(encoding="utf-8")

    scrivi()
    per, md = esegui()
    assert {m: (r["casi"], r["casi_attesi"], r["falsi_positivi"]["frasi"]) for m, r in per.items()} == {
        piccolo: (4, 4, 24), medio: (4, 4, 24), grande: (2, 2, 12)}
    assert all(r["funziona"] for r in per.values()) and "insieme): riuscita" in md
    scrivi(salta={(medio, G.genera_serie("prova3_extra")[1].caso.id, "verice")})
    per, md = esegui()
    assert "funziona" not in per[medio] and per[medio]["casi"] == 3 and per[piccolo]["funziona"]
    assert "incompleto, nessun esito" in md and "Esito della 7d" not in md
    # Il report di una serie sola non dà mai l'esito.
    assert "Esito della 7d" not in "\n".join(BD._righe_fase_7d(list(per.values())))
    with pytest.raises(SystemExit, match="una volta sola"):
        BD.fase_7d_unita(["prova3", "prova3"], cartelle, imp)


def test_i_rapporti_non_scrivono_il_percorso_della_cartella_utente(tmp_path):
    assert BD._cartella_pubblica(BD.CARTELLA_MISURE / "prova3") == "docs/misure/ab_documenti_duri/prova3"
    assert BD._cartella_pubblica(tmp_path / "prova3") == "prova3"
