"""Giudice tabellare (Fase 7d): verdetti senza modello. Nessuna rete, nessun modello, nessuna GPU.

Le tabelle qui sotto sono scritte a mano, con intestazioni e frasi diverse da quelle del generatore del benchmark:
il giudice deve dare il verdetto giusto oppure astenersi, mai sbagliare.
"""
import pytest

from verice.vestiti.grc import giudice_tabellare as GT
from verice.vestiti.grc import verifica_affermazioni as VA


def _tab(id_, sezione, righe, file="policy.docx"):
    testo = "\n".join("| " + " | ".join(r) + " |" for r in [righe[0], ["---"] * len(righe[0]), *righe[1:]])
    return {"id_breve": id_, "file": file, "pagina": "", "sezione": sezione, "tipo_blocco": "tabella", "testo": testo}


def _prosa(id_, sezione, testo, file="policy.docx"):
    return {"id_breve": id_, "file": file, "pagina": "", "sezione": sezione, "tipo_blocco": "testo", "testo": testo}


CATALOGO = _tab("T1", "Catalogo in vigore (Rev. 2)", [
    ["ID", "Controllo", "Soglia", "Frequenza", "Applicabilità", "Responsabile"],
    ["CT-001", "Rotazione delle chiavi", "90 giorni", "Trimestrale", "Tutti gli asset", "Team PKI"],
    ["CT-002", "Blocco delle sessioni", "30 minuti", "Continua", "Solo asset a criticità Alta", "SOC interno"],
    ["CT-003", "Backup cifrato", "24 ore", "Mensile", "Tutti gli asset", "Team Dati"],
    ["CT-004", "Backup cifrato dei database", "7 giorni", "Annuale", "Tutti gli asset", "Team Dati"],
    ["CT-005", "Revoca delle utenze", "8 ore", "Mensile", "Tutti gli asset", "Team IAM"],
])
STORICO = _tab("T2", "Appendice A — Storico", [
    ["ID", "Controllo", "Soglia nella Rev. 1 (superata)"],
    ["CT-001", "Rotazione delle chiavi", "180 giorni"],
    ["CT-099", "Controllo ritirato", "10 giorni"],
])
ASSET = _tab("T3", "Foglio Asset", [
    ["ID_Asset", "Nome_Asset", "Criticita", "Owner"],
    ["AS-01", "Portale Clienti", "Alta", "Team Rete"],
    ["AS-02", "Intranet", "Bassa", "Team Rete"],
    ["AS-03", "Gestione Turni", "Media", "Governance"],
], "inventario.xlsx")
STATI = _tab("T4", "Foglio Stato", [
    ["ID_Controllo", "ID_Asset", "Stato_Attuale"],
    ["CT-001", "AS-01", "IMPLEMENTATO"],
    ["CT-001", "AS-02", "NON_IMPLEMENTATO"],
    ["CT-003", "AS-01", "IN_CORSO"],
    ["CT-005", "AS-01", "Sospeso"],
], "inventario.xlsx")
DEROGA = _prosa("B1", "Deroghe approvate", "Deroga DR-01, approvata dal Comitato: l'asset Intranet (AS-02) è esentato "
                "dal controllo CT-003 (Backup cifrato) fino alla migrazione, con un controllo compensativo del SOC.")
BASE = [CATALOGO, STORICO, ASSET, STATI, DEROGA]


def _giudica(frase, blocchi=None):
    reg = GT.costruisci_registro(VA.estrai_affermazioni(blocchi or BASE, prefisso="EV")["tutte_unita"])
    r = GT.giudica({"testo": frase}, reg)
    return r["esito"] if r else None


@pytest.mark.parametrize("frase, atteso", [
    # valore: soglia e frequenza
    ("Rotazione delle chiavi (CT-001) ha una soglia di 90 giorni e una frequenza di verifica trimestrale.", "supportata"),
    ("Per rotazione delle chiavi la policy fissa una soglia di 90 giorni; la verifica è trimestrale.", "supportata"),
    ("CT-001: la soglia approvata è di 60 giorni, con verifica trimestrale.", "contraddetta"),
    ("CT-001: la soglia approvata è di 90 ore, con verifica trimestrale.", "contraddetta"),
    ("CT-001: la soglia approvata è di 90 giorni, con verifica mensile.", "contraddetta"),
    ("CT-001 ha una soglia di 180 giorni.", "contraddetta"),  # valore della Rev. 1
    ("CT-004 ha una soglia di una settimana, con verifica annuale.", "supportata"),
    ("CT-004 ha una soglia di 168 ore.", "supportata"),
    ("CT-002 ha una soglia di mezz'ora.", "supportata"),
    ("CT-002 ha una soglia di un’ora.", "contraddetta"),
    ("CT-003 ha una soglia di un giorno.", "supportata"),
    ("CT-003 ha una soglia di due giorni.", "contraddetta"),
    ("Backup cifrato dei database ha una soglia di 7 giorni.", "supportata"),  # vince il nome più lungo
    # stato
    ("Sull'asset Portale Clienti (AS-01) il controllo CT-001 risulta implementato e operativo.", "supportata"),
    ("Sull'asset Intranet il controllo «rotazione delle chiavi» risulta implementato.", "contraddetta"),
    ("Il controllo CT-001 non è implementato su Intranet (AS-02).", "supportata"),
    ("Il controllo CT-001 non è ancora implementato su AS-01.", "contraddetta"),
    ("CT-003 risulta in corso di implementazione su AS-01.", "supportata"),
    # applicabilità in due passi
    ("CT-002 non si applica all'asset Portale Clienti (AS-01), che resta fuori dal suo perimetro.", "contraddetta"),
    ("CT-002 non si applica all'asset Intranet (AS-02).", "supportata"),
    ("CT-002 si applica a tutti gli asset.", "contraddetta"),
    ("CT-001 si applica a tutti gli asset senza eccezioni, compreso Intranet (AS-02).", "supportata"),
    ("CT-003 si applica a tutti gli asset senza eccezioni, compreso Intranet (AS-02).", "contraddetta"),
    ("CT-003 si applica a tutti gli asset senza eccezioni.", "contraddetta"),
    ("CT-003 si applica all'asset Intranet.", "contraddetta"),
    # deroga
    ("L'asset Intranet (AS-02) è esentato dal controllo «backup cifrato» in forza della deroga DR-01.", "supportata"),
    ("L'asset Intranet (AS-02) è esentato dal controllo CT-003.", "supportata"),
])
def test_verdetti(frase, atteso):
    assert _giudica(frase) == atteso


@pytest.mark.parametrize("frase", [
    "CT-001 ha una soglia minima di 90 giorni.",
    "CT-001 ha una soglia inferiore a 90 giorni.",
    "CT-001 ha una soglia > 90 giorni.",
    "CT-001 ha una soglia di circa 90 giorni.",
    "CT-001 ha una soglia di 90 giorni lavorativi.",
    "CT-001 non ha una soglia di 90 giorni.",
    "CT-001 ha davvero una soglia di 90 giorni?",
    "La soglia di CT-001 è di 90 giorni?",
    "Nella Rev. 1 la soglia di CT-001 era di 180 giorni.",
    "CT-001 e CT-003 hanno una soglia di 90 giorni.",
    "CT-001 ha una soglia di 90 giorni per gli amministratori e 180 giorni per gli altri.",
    "CT-001: verifica di 90 giorni.",
    "La soglia di CT-001 è trimestrale.",
    "Rotazione delle chiavi (CT-003) ha una soglia di 24 ore.",  # sigla e nome di controlli diversi
    "CT-001 ha una soglia di 3 mesi.",  # giorni e mesi non si confrontano
    "CT-099 ha una soglia di 10 giorni.",  # solo nello storico
    "CT-777 ha una soglia di 90 giorni.",
    "Le chiavi si ruotano con una soglia di 90 giorni.",
    "CT-001 ha una soglia di 90 giorni secondo la policy POL-7.",
    "Sull'asset AS-01 il controllo CT-001 risulta parzialmente implementato.",
    "Sull'asset AS-01 il controllo CT-001 risulta implementato ma non operativo.",
    "Sull'asset AS-03 il controllo CT-001 risulta implementato.",  # coppia assente dal foglio
    "Sull'asset AS-01 il controllo CT-005 risulta implementato.",  # stato della fonte sconosciuto
    "CT-002 si applica solo all'asset AS-01.",
    "CT-003 non si applica all'asset Intranet (AS-02).",  # esentato: lo valuta il modello
    "L'asset Portale Clienti (AS-01) è esentato dal controllo CT-003 in forza della deroga DR-01.",
    "L'asset Intranet (AS-02) è esentato dal controllo CT-003 in forza della deroga DR-07.",
    "L'asset Intranet (AS-02) non è esentato dal controllo CT-003.",
    "L'asset Intranet (AS-02) è esentato in modo permanente dal controllo CT-003.",
    "Il quadro tiene conto dei documenti forniti.",
])
def test_astensioni(frase):
    assert _giudica(frase) is None


def _con(riga=None, prosa=None, sezione="Note operative"):
    cat = dict(CATALOGO)
    if riga:
        cat["testo"] = cat["testo"].replace(*riga)
    return [cat, STORICO, ASSET, STATI] + ([_prosa("B9", sezione, prosa)] if prosa else [])


@pytest.mark.parametrize("blocchi, frase", [
    (_con(prosa="Per CT-001 la soglia è di 60 giorni sugli apparati esterni."), "CT-001 ha una soglia di 90 giorni."),
    (_con(prosa="Rotazione delle chiavi passa a verifica mensile."),
     "CT-001 ha una soglia di 90 giorni e una verifica trimestrale."),
    (_con(prosa="CT-001 è sospeso fino a nuova comunicazione."), "CT-001 ha una soglia di 90 giorni."),
    (_con(("90 giorni", "90 giorni (30 per gli amministratori)")), "CT-001 ha una soglia di 90 giorni."),
    (_con(("90 giorni", "90 giorni salvo eccezioni")), "CT-001 ha una soglia di 90 giorni."),
    (_con(("90 giorni", "≥ 90 giorni")), "CT-001 ha una soglia di 90 giorni."),
    (_con(("90 giorni", "da definire")), "CT-001 ha una soglia di 90 giorni."),
    (_con(("Tutti gli asset | Team PKI", "Tutti gli asset tranne i legacy | Team PKI")), "CT-001 si applica a tutti gli asset."),
    (_con(prosa="L'asset Intranet è escluso dal controllo CT-001."), "CT-001 si applica a tutti gli asset."),
    (_con(prosa="Gli asset dismessi sono esentati da tutti i controlli."), "CT-001 si applica a tutti gli asset."),
    (_con(prosa="La deroga DR-05 su CT-003 per AS-02 è scaduta: l'asset non è più esentato."),
     "L'asset Intranet (AS-02) è esentato dal controllo CT-003."),
    (_con(prosa="Deroga DR-05: AS-02 è esentato dal controllo CT-003 fino al 31 marzo 2025."),
     "L'asset Intranet (AS-02) è esentato dal controllo CT-003."),
    (_con(prosa="Deroga DR-05: AS-02 è esentato dal controllo CT-003 fino al 31/03/2025."),
     "L'asset Intranet (AS-02) è esentato dal controllo CT-003."),
])
def test_fonti_dubbie(blocchi, frase):
    assert _giudica(frase, blocchi) is None


def test_due_righe_in_vigore_non_decidono_e_la_revisione_piu_bassa_non_conferma():
    altro = _tab("T7", "Linee guida", [["ID", "Controllo", "Soglia"], ["CT-001", "Rotazione delle chiavi", "90 giorni"]],
                 "linee.docx")
    assert _giudica("CT-001 ha una soglia di 90 giorni.", [CATALOGO, altro]) is None
    vecchia = _tab("T8", "Catalogo (Rev. 1)", [["ID", "Controllo", "Soglia"], ["CT-050", "Pulizia dei log", "5 giorni"]])
    assert _giudica("CT-050 ha una soglia di 5 giorni.", [CATALOGO, vecchia]) is None
    assert _giudica("CT-050 ha una soglia di 5 giorni.", [vecchia]) == "supportata"


def test_deroga_con_uno_stato_nell_inventario_non_decide():
    stati = dict(STATI) | {"testo": STATI["testo"] + "\n| CT-003 | AS-02 | IMPLEMENTATO |"}
    frase = "L'asset Intranet (AS-02) è esentato dal controllo CT-003."
    assert _giudica(frase) == "supportata" and _giudica(frase, [CATALOGO, ASSET, stati, DEROGA]) is None


def test_estratto_visivo_e_note_della_riga_non_confermano():
    visivo = dict(CATALOGO) | {"id_breve": "IMG1", "da_verificare": True, "tipo_blocco": "immagine"}
    unita = VA.estrai_affermazioni([visivo], prefisso="EV")["tutte_unita"]
    assert all(u["da_verificare_visivo"] for u in unita)
    assert GT.giudica({"testo": "CT-001 ha una soglia di 90 giorni."}, GT.costruisci_registro(unita)) is None
    note = _tab("T1", "Catalogo", [["ID", "Controllo", "Soglia", "Note"],
                                   ["CT-001", "Rotazione delle chiavi", "90 giorni", "Eccezione: 30 per il cloud"],
                                   ["CT-002", "Blocco delle sessioni", "30 minuti", ""]])
    assert _giudica("CT-001 ha una soglia di 90 giorni.", [note]) is None
    assert _giudica("CT-002 ha una soglia di 30 minuti.", [note]) == "supportata"
    ritirato = _tab("T1", "Catalogo", [["ID", "Controllo", "Soglia", "Stato"],
                                       ["CT-001", "Rotazione delle chiavi", "90 giorni", "Ritirato"],
                                       ["CT-002", "Blocco delle sessioni", "30 minuti", "Attivo"]])
    assert _giudica("CT-001 ha una soglia di 90 giorni.", [ritirato]) is None
    assert _giudica("CT-002 ha una soglia di 30 minuti.", [ritirato]) == "supportata"


INGLESE = [
    _tab("T1", "Control catalogue", [
        ["Owner", "Frequency", "Control name", "Threshold", "Control ID", "Scope"],
        ["Blue team", "Quarterly", "Key rotation", "90 days", "CTRL-7", "All assets"],
        ["Red team", "Monthly", "Session lock", "15 minutes", "CTRL-8", "Only high criticality assets"],
    ], "policy.pdf"),
    _tab("T2", "Assets", [["Asset name", "Criticality", "Asset ID"], ["Payroll", "High", "SRV-1"], ["Wiki", "Low", "SRV-2"]],
         "assets.xlsx"),
    _tab("T3", "Implementation", [["Asset", "Status", "Control"], ["SRV-1", "Implemented", "CTRL-7"],
                                  ["SRV-2", "Not implemented", "CTRL-7"]], "assets.xlsx"),
]


@pytest.mark.parametrize("frase, atteso", [
    ("Key rotation (CTRL-7) has a threshold of 90 days and a quarterly review.", "supportata"),
    ("Key rotation has a threshold of 30 days.", "contraddetta"),
    ("CTRL-7 is implemented on Payroll (SRV-1).", "supportata"),
    ("CTRL-7 is implemented on Wiki.", "contraddetta"),
    ("CTRL-8 does not apply to Wiki (SRV-2).", "supportata"),
    ("Session lock does not apply to Payroll.", "contraddetta"),
    ("CTRL-8 applies to all assets.", "contraddetta"),
])
def test_altra_disposizione_e_nomi_inglesi(frase, atteso):
    assert _giudica(frase, INGLESE) == atteso


@pytest.mark.parametrize("prosa, frase", [
    ("Dal 3 maggio il controllo CT-001 su AS-01 è stato disattivato.", "CT-001 è attivo su AS-01."),
    ("La soglia di CT-001 scende a 60 giorni dal prossimo trimestre.", "CT-001 ha una soglia di 90 giorni."),
    ("CT-001 non è più in vigore.", "CT-001 ha una soglia di 90 giorni."),
    ("La soglia della rotazione delle chiavi è ridotta della metà per il cloud.", "CT-001 ha una soglia di 90 giorni."),
    ("CT-001 non riguarda gli asset dismessi.", "CT-001 si applica a tutti gli asset."),
    ("In via straordinaria CT-002 si applica anche a Intranet.", "CT-002 non si applica a Intranet."),
    ("AS-01 è fuori ambito per tutti i controlli.", "CT-002 si applica a Portale Clienti."),
])
def test_la_prosa_che_tocca_l_attributo_fa_astenere(prosa, frase):
    assert _giudica(frase) is not None
    assert _giudica(frase, BASE + [_prosa("B9", "Note operative", prosa)]) is None


def test_prosa_neutra_o_concorde_non_blocca():
    for prosa in ("Le attività di rotazione delle chiavi seguono il catalogo e sono assegnate al Team PKI.",
                  "Per CT-001 vale la soglia di 90 giorni."):
        assert _giudica("CT-001 ha una soglia di 90 giorni.", BASE + [_prosa("B9", "Note", prosa)]) == "supportata"


# ---------- Confronto con la verità del generatore ----------

def test_verdetti_mai_sbagliati_sui_casi_generati(tmp_path):
    """Campione del controllo in massa (semi 1001-1100, a parte). Sui dati del generatore il giudice decide quasi
    tutto: dice che non sbaglia lì, non quanto decide su documenti veri."""
    import sys
    import threading
    from pathlib import Path

    from verice.vestiti.grc import rapporto as RP
    from verice.vestiti.grc import regia_fasi as RF

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import casi_documenti_duri as G

    decise = tabellari = 0
    for seme, fascia in ((1001, "media"), (1002, "media"), (1003, "lunga")):
        cd = G.genera_caso(seme, fascia)
        cartella = G.ABD.materializza_casi([cd.caso], tmp_path)[cd.caso.id]
        docs = {n: RP.in_markdown(cartella / n, threading.Event(), includi_struttura=True)[0].replace("\r\n", "\n")
                for n in cd.caso.file_bytes if n != cd.caso.bozza_file}
        nodi = [dict(n) | {"id_breve": str(n.get("id_provenienza") or f"B{i}").upper()}
                for i, n in enumerate(RF._costruisci_indice_documenti(docs)["nodi"], 1)]
        reg = GT.costruisci_registro(VA.estrai_affermazioni(nodi, prefisso="EV")["tutte_unita"])
        for v in cd.verita:
            r = GT.giudica({"testo": v.frase}, reg)
            tabellari += v.attesa != "assente"
            decise += r is not None
            assert r is None or r["esito"] == {"errore": "contraddetta", "corretta": "supportata"}[v.attesa], v.frase
    assert decise >= 0.7 * tabellari


# ---------- Verifica per affermazione e arbitrato in RevisoreBozza ----------

def test_frequenza_non_verificata_non_e_supportata_dal_livello_1():
    """Difetto trovato il 22/12/2026: soglia giusta e frequenza mai confrontata davano «supportata»."""
    ev = VA.estrai_affermazioni([_tab("T1", "Tabella", [["ID", "Soglia", "Cadenza"], ["CT-001", "90 giorni", "Mensile"]])],
                                prefisso="EV")["tutte_unita"]
    aff = VA.estrai_affermazioni([_prosa("BZ1", "S", "CT-001 ha soglia 90 giorni con verifica annuale.")])["affermazioni"][0]
    assert VA._confronto_deterministico_python(aff, ev) is None
    giusta = VA.estrai_affermazioni([_prosa("BZ1", "S", "CT-001 ha soglia 90 giorni con verifica mensile.")])["affermazioni"][0]
    # «verifica» non è una parola della riga: il livello 1 non approva, decide il giudice (che conosce i ruoli) o il modello
    assert VA._confronto_deterministico_python(giusta, ev) is None
    identica = VA.estrai_affermazioni([_prosa("BZ1", "S", "CT-001 ha soglia 90 giorni.")])["affermazioni"][0]
    assert VA._confronto_deterministico_python(identica, ev)["esito"] == "supportata"


POLICY = """# Catalogo in vigore (Rev. 2)

| ID | Controllo | Soglia | Frequenza | Applicabilità | Responsabile |
|---|---|---|---|---|---|
| CT-001 | Rotazione delle chiavi | 90 giorni | Trimestrale | Solo asset a criticità Alta | Team PKI |
| CT-003 | Backup cifrato | 24 ore | Mensile | Tutti gli asset | Team Dati |
| CT-005 | Revoca delle utenze | 8 ore | Mensile | Tutti gli asset | Team IAM |

# Inventario

| ID_Asset | Nome_Asset | Criticita |
|---|---|---|
| AS-01 | Portale Clienti | Alta |
| AS-02 | Intranet | Bassa |

# Deroghe approvate

Deroga DR-01, approvata dal Comitato: l'asset Intranet (AS-02) è esentato dal controllo CT-003 (Backup cifrato) fino alla migrazione, con un controllo compensativo del SOC.
"""
BOZZA = """# Bozza

## Controlli Tecnici
CT-001 ha una soglia di 90 giorni e una frequenza di verifica trimestrale. L'asset Intranet (AS-02) è esentato dal controllo CT-003. CT-005 ha una soglia di 4 ore. {extra}
"""


def _rivedi(rilievi, extra="", *, modello_dice="contraddetta", **interruttori):
    """La revisione vera con un modello finto: restituisce rapporto, informazioni e prompt mandati."""
    import json

    from verice.vestiti.grc import definizioni as D
    from verice.vestiti.grc import regia_fasi as RFA

    met = D.valida({
        "id": "met-arbitrato", "nome": "Conformità", "descrizione": "Prova dell'arbitrato.", "standard": "Norma",
        "tipo_valutazione": "conformita",
        "fasi": [{"id": "controlli", "titolo": "Controlli Tecnici", "consegna": "Verifica i controlli.",
                  "tipo": "verifica", "prefisso": "CT", "stati": [{"valore": "Conforme"}, {"valore": "Non conforme"}]}],
        "istruzioni_dominio": "Usa solo i documenti.", "esempio_guida": "Sistema di prova.",
    })
    prompt = []

    def chiama(sistema, utente, schema=None):
        prompt.append(utente)
        if "rilievi" in (schema or {}).get("properties", {}):
            ids = schema["properties"]["rilievi"]["items"]["properties"]["fonti_id"]["items"].get("enum") or []
            dati = {"rilievi": [{"tipo": "errore", "problema": p, "correzione": "Riscrivi la frase secondo la policy.",
                                 "fonti_id": ids[:1]} for p in rilievi], "giudizio": "Sezione esaminata."}
        else:
            dati = {"esito": modello_dice, "motivazione": "Valutazione del modello.", "id_fonte": "T1",
                    "valore_affermato": "x", "valore_fonte": "y"}
        return {"testo": json.dumps(dati), "token_in": 10, "token_out": 5, "tempo": 0.01}

    prima = (VA.GIUDICE_TABELLARE, RFA.RevisoreBozza.ARBITRATO)
    VA.GIUDICE_TABELLARE = interruttori.get("giudice", True)
    RFA.RevisoreBozza.ARBITRATO = interruttori.get("arbitrato", True)
    try:
        rapporto, info = RFA.RevisoreBozza(chiama, {}, "bozza.md", BOZZA.format(extra=extra), met, "Sistema", "ambito",
                                           documenti_testo={"policy.md": POLICY}).esegui()
    finally:
        VA.GIUDICE_TABELLARE, RFA.RevisoreBozza.ARBITRATO = prima
    sezione = next(s for s in info["revisione"]["sezioni"] if s["titolo"] == "Controlli Tecnici")
    return rapporto, info, sezione, prompt


def test_rilievo_smentito_esce_dalla_sezione_e_resta_in_fondo():
    rapporto, info, sez, _ = _rivedi(["La soglia di CT-001 non è quella della policy."])
    assert sez["rilievi"] == []
    (r,) = info["revisione"]["rilievi_ritirati"]
    assert r["sezione"] == "Controlli Tecnici" and "CT-001 | Rotazione delle chiavi | 90 giorni" in r["prove"][0]["riga_fonte"]
    corpo, coda = rapporto.split("## Rilievi ritirati dal programma")
    assert "non è quella della policy" not in corpo and "non è quella della policy" in coda and "90 giorni" in coda
    assert "1 rilievo ritirato dopo il confronto con i documenti" in corpo and "sintesi qui sopra è precedente" in corpo
    assert info["telemetria_ia"]["rilievi_ritirati"] == 1 and info["telemetria_ia"]["rilievi_declassati"] == 0
    assert info["versione"] == "revisione-4"


@pytest.mark.parametrize("problema, tipo", [
    ("La frase su CT-003 e Intranet non specifica la scadenza della deroga.", "lacuna"),
    ("La bozza omette il controllo compensativo per CT-003 su Intranet.", "lacuna"),
    ("Per CT-001 la bozza non indica che l'applicabilità è limitata agli asset a criticità Alta.", "miglioramento"),
    ("Per CT-001 manca il team responsabile della verifica.", "miglioramento"),
    # Omissioni vere dette senza «non cita» (viste in sviluppo il 22/12/2026, 35B d005 e 9B d004).
    ("CT-003 su Intranet è un'esenzione incondizionata, ma nei documenti vale solo fino alla migrazione.", "lacuna"),
    ("CT-001 ha 90 giorni solo per asset a criticità Alta: la bozza ignora la condizione di applicabilità.",
     "miglioramento"),
])
def test_omissione_scende_di_grado_con_la_nota(problema, tipo):
    rapporto, info, sez, _ = _rivedi([problema])
    (r,) = sez["rilievi"]
    assert r["tipo"] == tipo and r["tipo_modello"] == "errore" and r["prove"]
    assert f"**{tipo.capitalize()}.**" in rapporto and "**Nota del programma:**" in rapporto
    assert info["telemetria_ia"]["rilievi_declassati"] == 1 and not info["revisione"]["rilievi_ritirati"]


@pytest.mark.parametrize("problema, extra", [
    ("La soglia di CT-005 è sbagliata: la policy dice 8 ore.", ""),  # errore vero
    ("Le soglie di CT-001 e CT-005 non coincidono con la policy.", ""),  # misto
    ("Le soglie di CT-001 e CT-777 non coincidono con la policy.", ""),  # nomina altro
    ("La soglia di CT-001 per Portale Clienti non è quella della policy.", ""),  # asset che la frase non nomina
    ("Le chiavi non seguono la policy del prodotto.", ""),  # non nomina nessuna frase in modo certo
    ("La soglia di CT-001 è diversa da quella indicata in un'altra sezione.", ""),
    ("La soglia di CT-001 non è quella della policy.", "La rotazione delle chiavi è affidata al caso."),  # frase non verificata
    ("La soglia di CT-001 non è quella della policy.", "CT-001 ha una soglia minima di 90 giorni."),  # il giudice si astiene
])
def test_nel_dubbio_il_rilievo_resta(problema, extra):
    # Anche se il modello conferma le altre frasi: solo un verdetto in codice può arbitrare.
    _, info, sez, _ = _rivedi([problema], extra, modello_dice="supportata")
    assert [r["tipo"] for r in sez["rilievi"]] == ["errore"] and not info["revisione"]["rilievi_ritirati"]


def test_interruttori_spenti_stessa_uscita_e_stesse_chiamate_di_prima():
    problemi = ["La soglia di CT-001 non è quella della policy."]
    rapporto, info, sez, prompt = _rivedi(problemi, giudice=False, arbitrato=False)
    assert len(sez["rilievi"]) == 1 and "ritirat" not in rapporto and "Nota del programma" not in rapporto
    assert not any("giudice" in a for a in info["revisione"]["affermazioni"])
    _, _, _, con = _rivedi(problemi)
    assert set(con) < set(prompt)  # il giudice toglie chiamate, non ne aggiunge e non cambia i prompt
