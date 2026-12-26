"""TDD tests for Step 3: deterministic targeted analysis of confidential detailed documents."""
import json
import os
import time
from pathlib import Path

from verice import documenti_mirati as DM
from verice.vestiti.grc import regia_fasi as RFA


def _crea_corpus(radice: Path) -> None:
    radice.mkdir(parents=True, exist_ok=True)
    (radice / "specifica_sicurezza.md").write_text(
        "# Specifica Sicurezza\n\n"
        "## Sez. 1 Requisiti generali\n"
        "Tutti i moduli devono loggare gli accessi falliti.\n\n"
        "## Sez. 2 Controllo accessi CTL-02\n"
        "Il controllo CTL-02 richiede autenticazione forte MFA entro 5 secondi. "
        "Per la conservazione delle chiavi hardware vedi Tabella 3 e Allegato B.\n\n"
        "## Tabella 3 Soglie chiavi hardware\n"
        "| Parametro | Valore |\n|---|---|\n| Rotazione | 90 giorni |\n| Timeout | 15 minuti |\n\n"
        "## Allegato B Procedura emergenza REQ-09\n"
        "REQ-09: In caso di revoca urgente, disabilitare il token entro 10 minuti.\n",
        encoding="utf-8",
    )
    (radice / "appendice_archivio.txt").write_text(
        "[Pagina 1]\n"
        "Appendice operativa.\n"
        "[Pagina 4]\n"
        "Sezione 4.2 Conservazione log\n"
        "I log firmati sono conservati per 365 giorni nell'archivio cifrato.\n"
        + ("Nota descrittiva di contesto sui server regionali. " * 120) + "\n"
        "[Pagina 9]\n"
        "REQ-14 Verifica periodica\n"
        "Controllo trimestrale delle chiavi di backup.\n",
        encoding="utf-8",
    )


def _istantanea(radice: Path) -> dict[str, bytes]:
    return {p.relative_to(radice).as_posix(): p.read_bytes() for p in sorted(radice.rglob("*")) if p.is_file()}


def test_indice_sola_lettura_cache_mtime_e_dimensione(tmp_path):
    sorg = tmp_path / "riservati"
    cache = tmp_path / "cache_indice"
    _crea_corpus(sorg)
    prima_foto = _istantanea(sorg)

    ind1 = DM.aggiorna_indice_documenti(sorg, cache)
    assert ind1["statistiche"]["aggiornati"] == 2
    assert ind1["statistiche"]["da_cache"] == 0
    assert _istantanea(sorg) == prima_foto
    assert (cache / "indice" / "manifest.json").is_file()

    # Nessuna modifica -> 100% cache hit
    ind2 = DM.aggiorna_indice_documenti(sorg, cache)
    assert ind2["statistiche"]["da_cache"] == 2
    assert ind2["statistiche"]["aggiornati"] == 0

    # Modifica di 1 solo file (cambio dimensione/mtime_ns) -> invalida SOLO quello
    target = sorg / "specifica_sicurezza.md"
    target.write_text(target.read_text(encoding="utf-8") + "\nNota aggiornata.\n", encoding="utf-8")
    st = target.stat()
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
    ind3 = DM.aggiorna_indice_documenti(sorg, cache)
    assert ind3["statistiche"]["aggiornati"] == 1
    assert ind3["statistiche"]["da_cache"] == 1

    # Verifica estrazione marcatori pagina e sigle
    pagine = {n.get("pagina") for n in ind3["nodi"] if n.get("pagina")}
    assert any("pag." in p for p in pagine)
    assert "code:ctl-02" in ind3["sigle_indicizzate"]
    assert "code:req-09" in ind3["sigle_indicizzate"]

    # Rimozione di un file -> pulizia cache
    (sorg / "appendice_archivio.txt").unlink()
    ind4 = DM.aggiorna_indice_documenti(sorg, cache)
    assert ind4["statistiche"]["rimossi"] == 1


def test_recupero_mirato_ibrido_sigla_e_espansione_un_salto(tmp_path):
    sorg = tmp_path / "riservati"
    cache = tmp_path / "cache"
    _crea_corpus(sorg)
    ind = DM.aggiorna_indice_documenti(sorg, cache)

    res = DM.recupera_mirato(
        ind,
        "Cosa prevede CTL-02 per l'autenticazione MFA e le soglie chiavi?",
        budget_caratteri=2400,
        espandi_un_salto=True,
    )
    assert res["caratteri"] <= 2400
    assert res["blocchi"]
    testi_trovati = "\n".join(b["testo"] for b in res["blocchi"])
    assert "CTL-02" in testi_trovati
    # Espansione 1 salto deve recuperare almeno uno dei rimandi espliciti (Tabella 3 o Allegato B / REQ-09)
    assert res["rimandi_aggiunti"]
    assert ("90 giorni" in testi_trovati) or ("REQ-09" in testi_trovati)
    # Metadati di provenienza completi
    for b in res["blocchi"]:
        assert b["file"] and b["sezione"] and b["bid"].startswith("B")


def test_stato_lavorazione_atomico_compatto_e_resiliente(tmp_path):
    p = tmp_path / "stato_lavorazione.json"
    # JSON corrotto non esplode
    p.write_text("{corrotto", encoding="utf-8")
    st = DM.StatoLavorazione(p, segreti=["CANARY-XYZ-99"])
    assert st.dati["id_assegnati"] == []

    st.registra_passo(
        "Ambito",
        nuovi_id=["ID-01"],
        decisioni=["Segreto da non copiare: CANARY-XYZ-99"],
        riferimenti=["specifica_sicurezza.md · Sez. 2"],
        da_verificare=["Verificare Allegato B"],
    )
    assert p.is_file()
    raw = p.read_text(encoding="utf-8")
    assert "CANARY-XYZ-99" not in raw
    assert "[SEGRETO]" in raw

    # Ricarica da disco e controlla riepilogo compatto senza prosa lunga
    st2 = DM.StatoLavorazione(p, segreti=["CANARY-XYZ-99"])
    assert st2.dati["id_assegnati"] == ["ID-01"]
    assert st2.dati["sezioni_completate"] == ["Ambito"]
    compatto = st2.riepilogo_compatto()
    assert "ID-01" in compatto and "specifica_sicurezza.md" in compatto
    assert "CANARY-XYZ-99" not in compatto


def test_precontrollo_bozza_e_integrazione_grc():
    bozza_rotta = (
        "# Analisi tecnica\n\n"
        "## Sezione 1 Introduzione\n"
        "Si applica la procedura indicata in Sezione 9.4 e Tabella 7.\n"
        "Per i dettagli operativi vedi Allegato Z e il requisito REQ-99.\n\n"
        "## Tabella 1 Riepilogo\n"
        "Riferimento noto REQ-01.\n"
    )
    esito = DM.precontrollo_bozza(
        bozza_rotta,
        sezioni_attese=["Introduzione", "Piano di risposta"],
    )
    assert esito["ok"] is False
    assert "Piano di risposta" in esito["sezioni_mancanti"]
    rotti = " ".join(esito["rimandi_rotti"]).lower()
    assert "9.4" in rotti
    assert "7" in rotti
    assert "allegato z" in rotti
    assert "req-99" in rotti

    bozza_valida = (
        "## Sezione 1 Introduzione\n"
        "Vedi Tabella 1 e REQ-01 in Sezione 2.\n\n"
        "## Sezione 2 Piano\n"
        "Dettagli REQ-01.\n\n"
        "## Tabella 1 Dati\n"
        "Valori.\n"
    )
    ok = DM.precontrollo_bozza(bozza_valida, sezioni_attese=["Introduzione", "Piano"])
    assert ok["ok"] is True
    assert ok["rimandi_rotti"] == []

    # Verifica integrazione in regia_fasi.controlli_bozza
    d = {
        "id": "demo", "nome": "Demo", "tipo_valutazione": "conformita",
        "fasi": [
            {"id": "f1", "tipo": "testo", "titolo": "Introduzione", "consegna": "Scrivi."},
        ],
    }
    esame = RFA.controlli_bozza(d, "## Introduzione\nCome previsto in Tabella 8 e Allegato K (specifica_sicurezza.md).")
    assert any(c["tipo"] == "rimando_interno_rotto" for c in esame["controlli"])


def test_postcontrollo_output_citazioni_e_igiene_segreti():
    blocchi = [
        {"bid": "B1", "file": "specifica.pdf", "sezione": "Sez. 2 MFA", "pagina": "pag. 4", "testo": "Timeout 15 minuti."},
    ]
    tok_finto = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    risposta = (
        "La scadenza è 15 minuti [fonte: specifica.pdf · pag. 4].\n"
        "Il backup costa 50.000 euro [fonte: inventario_fantasma.pdf · pag. 99] [B9].\n"
        f"Token segreto trapelato: CANARY-SECRET-42 e {tok_finto}.\n"
    )
    out = DM.postcontrollo_output(risposta, blocchi, segreti=["CANARY-SECRET-42"])
    assert out["ok"] is False
    assert "CANARY-SECRET-42" not in out["testo"]
    assert tok_finto not in out["testo"]
    assert "[SEGRETO]" in out["testo"]
    assert any("specifica.pdf" in c for c in out["citazioni_verificate"])
    assert any("inventario_fantasma.pdf" in c or "B9" in c for c in out["citazioni_non_riscontrate"])
    assert "[NON RISCONTRATO NEGLI ESTRATTI]" in out["testo"]


def test_esegui_pezzo_per_pezzo_creazione_e_revisione(tmp_path):
    sorg = tmp_path / "riservati"
    cache = tmp_path / "cache"
    _crea_corpus(sorg)
    ind = DM.aggiorna_indice_documenti(sorg, cache)
    stato_path = tmp_path / "lavoro" / "stato_lavorazione.json"
    st = DM.StatoLavorazione(stato_path, segreti=["TOP-SECRET-777"])

    prompt_visti = []

    def finto_chiama(sezione, prompt, ctx):
        prompt_visti.append(prompt)
        if "Accessi" in sezione["titolo"]:
            return {
                "testo": "Il controllo CTL-02 usa MFA [fonte: specifica_sicurezza.md] con segreto TOP-SECRET-777.",
                "nuovi_id": ["SEC-01"],
                "decisioni": ["MFA obbligatoria in 5s"],
                "riferimenti": ["specifica_sicurezza.md · Sez. 2"],
            }
        return {
            "testo": "I log restano 365 giorni [fonte: appendice_archivio.txt · pag. 4].",
            "nuovi_id": ["SEC-02"],
            "decisioni": ["Conservazione 365g"],
            "riferimenti": ["appendice_archivio.txt · pag. 4"],
        }

    sezioni = [
        {"titolo": "Accessi e MFA", "query": "CTL-02 autenticazione MFA"},
        {"titolo": "Conservazione log", "query": "Sezione 4.2 conservazione log 365"},
    ]
    ris = DM.esegui_pezzo_per_pezzo(
        "creazione", sezioni, ind, st, finto_chiama, budget_blocchi=1800, segreti=["TOP-SECRET-777"]
    )
    assert len(ris["sezioni"]) == 2
    assert st.dati["id_assegnati"] == ["SEC-01", "SEC-02"]
    assert "TOP-SECRET-777" not in ris["testo"]
    assert "TOP-SECRET-777" not in stato_path.read_text(encoding="utf-8")
    # Al passo 2 riceve lo stato compatto (SEC-01), NON la prosa integrale del passo 1
    assert "SEC-01" in prompt_visti[1]
    assert "Il controllo CTL-02 usa MFA" not in prompt_visti[1]

    # Revisione su bozza con rimando rotto esegue il precontrollo deterministico prima del modello
    rev = DM.esegui_pezzo_per_pezzo(
        "revisione", sezioni, ind, DM.StatoLavorazione(tmp_path / "lavoro" / "rev_stato.json"),
        finto_chiama, bozza_esistente="## Accessi e MFA\nVedi Tabella 99.\n",
    )
    assert rev["precontrollo"]["ok"] is False
    assert rev["precontrollo"]["rimandi_rotti"]


# ---------- confronti bozza/tabella in «Revisiona bozza» (21/12/2026) ----------

_T1 = {"bid": "B2", "id_provenienza": "T1",
       "testo": "[Tabella T1] | Parametro | Valore |\n| RTO sistema core | 4 ore |\n| Retention log | 180 giorni |"}
_B1 = {"bid": "B1", "testo": "Il tempo massimo di ripristino (RTO sistema core) è stabilito in 24 ore."}
_BOZZA = "RTO sistema core: 24 ore. Retention log: 30 giorni."


def _non_riscontrati(frase, testi_noti=()):
    return DM.verifica_riferimenti_strutturati(frase, [_T1, _B1], testi_noti)["valori_tabella_non_riscontrati"]


def test_il_confronto_con_un_altro_blocco_citato_non_e_un_valore_inventato():
    assert _non_riscontrati("La bozza indica un RTO di 24 ore [B1], mentre la tabella [T1] impone 4 ore.") == []


def test_il_confronto_con_la_bozza_in_revisione_non_e_un_valore_inventato():
    frase = "La bozza dichiara 30 giorni di retention, contro i 180 giorni della tabella [T1]."
    assert _non_riscontrati(frase, (_BOZZA,)) == []
    # Senza la bozza il comportamento è quello di prima.
    assert _non_riscontrati(frase) == [{"tabella": "[T1]", "valore": "30 giorni"}]


def test_il_numero_della_bozza_attribuito_alla_tabella_resta_segnalato():
    """Senza un valore vero della tabella nella frase non è un confronto: è l'errore da trovare."""
    assert _non_riscontrati("La tabella [T1] impone una retention di 30 giorni.", (_BOZZA,)) == [
        {"tabella": "[T1]", "valore": "30 giorni"}]


def test_un_valore_inventato_resta_segnalato_anche_in_un_confronto():
    # Senza un valore vero della tabella la frase non è un confronto: si segnalano 8 (inventato) e anche 24.
    assert _non_riscontrati("La bozza indica 24 ore, mentre [T1] impone 8 ore.", (_BOZZA,)) == [
        {"tabella": "[T1]", "valore": "24 ore"}, {"tabella": "[T1]", "valore": "8 ore"}]
    # «4 ore» non si confonde con «24 ore» della bozza né della tabella.
    assert _non_riscontrati("[T1] impone 4 ore, la bozza 24 ore e il contratto 14 ore.", (_BOZZA,)) == [
        {"tabella": "[T1]", "valore": "14 ore"}]


def test_il_postcontrollo_passa_i_testi_noti():
    frase = "La bozza indica 24 ore, mentre [T1] impone 4 ore."
    assert DM.postcontrollo_output(frase, [_T1, _B1])["verifica_strutturata"]["valori_tabella_non_riscontrati"]
    assert not DM.postcontrollo_output(frase, [_T1, _B1], testi_noti=(_BOZZA,))[
        "verifica_strutturata"]["valori_tabella_non_riscontrati"]


# ---------- Fase 7c: tabella più grande del budget → estratto per righe pertinenti ----------

_RIGA_116 = "| CT-116 | Rotazione dei certificati dei servizi esposti su Internet | 180 giorni | Annuale | Team PKI |"


def _catalogo_grande(righe: int = 120) -> str:
    dati = [_RIGA_116 if i == 116 else
            f"| CT-{i:03d} | Verifica periodica del presidio numero {i} della rete aziendale interna | {i} giorni | "
            f"Mensile | Team {i % 7} |" for i in range(1, righe + 1)]
    return ("[Tabella T1 · Sez. 2 Catalogo dei controlli]\n| ID | Controllo | Soglia | Frequenza | Responsabile |\n"
            "| --- | --- | --- | --- | --- |\n" + "\n".join(dati))


def _indice_catalogo(righe: int = 120) -> dict:
    md = ("## Sez. 2 Catalogo dei controlli\n\nIl catalogo dei controlli in vigore è nella tabella seguente.\n\n"
          + _catalogo_grande(righe) + "\n\n## Sez. 3 Ruoli\n\nIl responsabile della sicurezza coordina le verifiche.\n")
    return RFA._costruisci_indice_documenti({"policy.docx": md})


def test_estratto_tabella_tiene_la_riga_pertinente_oltre_il_taglio():
    tab = _catalogo_grande()
    assert tab.index("| CT-116 |") > 12_500  # la riga sta dove il troncamento in testa non arrivava
    est = DM.estratto_tabella(tab, "rotazione dei certificati dei servizi esposti su Internet", 6000)
    t = est["testo"]
    assert _RIGA_116 in t
    assert t.startswith("[Tabella T1 · Sez. 2 Catalogo dei controlli]\n| ID | Controllo |")
    assert "| --- | --- |" in t
    assert "[Estratto di T1:" in t and "su 120" in t and "esistono nel documento" in t
    assert "(prima riga: CT-001; ultima riga: CT-120)" in t
    assert len(t) <= 6000
    righe_dati = [r for r in t.splitlines()[3:] if r.startswith("| CT-")]
    assert est["righe_mostrate"] == len(righe_dati) < 120 and est["righe_totali"] == 120
    # Ordine originale delle righe, non di punteggio.
    assert righe_dati == sorted(righe_dati)
    # La sigla della domanda porta dentro la sua riga anche senza parole in comune.
    assert "| CT-117 |" in DM.estratto_tabella(tab, "che cosa dice CT-117?", 1500)["testo"]
    # Nessuna riga pertinente: le prime righe, con lo stesso avviso.
    est0 = DM.estratto_tabella(tab, "zzz", 1200)
    assert "| CT-001 |" in est0["testo"] and "[Estratto di T1:" in est0["testo"]
    assert DM.estratto_tabella("testo senza tabella", "x", 5000) is None


def test_recupero_mirato_usa_l_estratto_con_copertura_onesta():
    ind = _indice_catalogo()
    rec = DM.recupera_mirato(ind, "rotazione dei certificati dei servizi esposti su Internet nel catalogo",
                             budget_caratteri=12_000)
    assert rec["caratteri"] <= 12_000
    t1 = next(b for b in rec["blocchi"] if b["id_provenienza"] == "T1")
    assert _RIGA_116 in t1["testo"]
    assert t1["troncato"] is True and t1["estratto_per_righe"] is True
    assert t1["righe_totali"] == 120
    assert t1["righe_lette"] == sum(r.startswith("| CT-") for r in t1["testo"].splitlines()) < 120
    assert len(t1["testo"]) <= 12_000 * DM.QUOTA_ESTRATTO_TABELLA
    assert any("estratto per pertinenza" in a and "su 120" in a for a in rec["avvisi_copertura"])
    assert "[… troncato per budget]" not in rec["testo"]


def test_una_tabella_che_entra_resta_intera():
    rec = DM.recupera_mirato(_indice_catalogo(10), "verifica periodica del presidio", budget_caratteri=12_000)
    t1 = next(b for b in rec["blocchi"] if b["id_provenienza"] == "T1")
    assert t1["troncato"] is False and t1["righe_lette"] == t1["righe_totali"] == 10
    assert "Estratto di" not in t1["testo"] and "| CT-010 |" in t1["testo"]


def test_la_prosa_troppo_lunga_resta_troncata_in_testa():
    ind = {"nodi": [{"id": "n1", "file": "a.md", "sezione": "Sez. 1", "testo": "parola chiave " * 800,
                     "tipo_blocco": "testo", "chiavi_rif": []}], "grafo": {}}
    rec = DM.recupera_mirato(ind, "parola chiave", budget_caratteri=2000)
    assert "[… troncato per budget]" in rec["testo"]
    assert rec["blocchi"][0]["troncato"] is True and "estratto_per_righe" not in rec["blocchi"][0]


def test_con_l_interruttore_spento_la_tabella_si_tronca_in_testa(monkeypatch):
    monkeypatch.setattr(DM, "ESTRATTO_TABELLE_PER_RIGHE", False)
    rec = DM.recupera_mirato(_indice_catalogo(), "CT-116 rotazione dei certificati", budget_caratteri=12_000)
    t1 = next(b for b in rec["blocchi"] if b["id_provenienza"] == "T1")
    assert "[… troncato per budget]" in rec["testo"]
    assert "| CT-001 |" in t1["testo"] and _RIGA_116 not in t1["testo"]
    assert "estratto_per_righe" not in t1
