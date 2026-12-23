"""Suite held-out di 36 nuovi casi GRC non usati durante lo sviluppo iniziale di `r3_neurosimbolico.py`.

Verifica in modo deterministico:
- astensione obbligatoria (`None`) su giorni lavorativi vs solari/calendario, negazioni/eccezioni,
  soggetti/qualificatori diversi e ID che differiscono per caratteri reali (non omoglifi);
- equivalenze esatte (`12 mesi == 1 anno`, `24 mesi == 2 anni`, `2 settimane == 14 giorni`,
  `48 ore == 2 giorni`, `120 minuti == 2 ore`, `non oltre` == `entro`);
- contraddizioni reali su soglie, direzioni invertite e omoglifi puri (`0/O`, `1/I/L`, `5/S`, `8/B`, `2/Z`).
"""
import pytest

from verice.vestiti.grc import r3_neurosimbolico as R3G

# 26 nuovi casi di vincoli comparativi/unità/negazione/soggetti/lavorativi.
CASI_VINCOLO_HELDOUT = [
    # --- Equivalenze calendario mesi/anni ---
    ("h01_12mesi_1anno_esatto", "Archiviazione audit per 12 mesi.", "Archiviazione audit per 1 anno.", "supportata"),
    ("h02_24mesi_2anni_almeno", "Conservazione log per almeno 24 mesi.", "Conservazione log per almeno 2 anni.", "supportata"),
    ("h03_18mesi_vs_1anno_entro", "Revisione certificati entro 18 mesi.", "Revisione certificati entro 1 anno.", "contraddetta"),
    ("h04_6mesi_vs_1anno_almeno", "Rotazione chiavi almeno ogni 6 mesi.", "Rotazione chiavi almeno ogni 1 anno.", "contraddetta"),
    ("h05_1anno_vs_365giorni_astensione", "Conservazione log per 365 giorni.", "Conservazione log per 1 anno.", None),
    ("h06_30giorni_vs_1mese_astensione", "Ritenzione backup per 30 giorni.", "Ritenzione backup per 1 mese.", None),
    ("h07_5giorni_vs_1mese_disgiunti", "Ritenzione backup entro 5 giorni.", "Ritenzione backup entro 1 mese.", "contraddetta"),

    # --- Giorni lavorativi vs calendario ---
    ("h08_lav_vs_solari_uguale_num", "Presa in carico patch entro 5 giorni lavorativi.", "Presa in carico patch entro 5 giorni.", None),
    ("h09_lav_vs_calendario", "Chiusura ticket entro 10 giorni lavorativi.", "Chiusura ticket entro 10 giorni di calendario.", None),
    ("h10_business_vs_calendar_en", "Patch SLA within 2 business days.", "Patch SLA within 2 calendar days.", None),
    ("h11_workdays_vs_hours_en", "Escalation within 1 workday.", "Escalation within 24 hours.", None),
    ("h12_lav_contesto_asimmetrico", "In giorni lavorativi la chiusura avviene entro 3 giorni.", "La chiusura avviene entro 3 giorni.", None),
    ("h13_entrambi_lavorativi_ok", "Consegna report entro 5 giorni lavorativi.", "Consegna report entro 5 giorni lavorativi.", "supportata"),
    ("h14_entrambi_lavorativi_err", "Consegna report entro 7 giorni lavorativi.", "Consegna report entro 5 giorni lavorativi.", "contraddetta"),

    # --- Negazioni ed eccezioni ---
    ("h15_negazione_bozza_non", "Il sistema non impone il blocco sessione entro 15 minuti.", "Il sistema impone il blocco sessione entro 15 minuti.", None),
    ("h16_negazione_fonte_not", "Session lock within 15 minutes.", "Policy does not enforce session lock within 15 minutes.", None),
    ("h17_senza_limite", "Conservazione log senza obbligo di 12 mesi.", "Conservazione log per 12 mesi.", None),
    ("h18_eccezione_tranne", "Notifica entro 24 ore tranne per sistemi isolati.", "Notifica entro 24 ore.", None),
    ("h19_eccezione_deroga", "Patch entro 7 giorni con deroga approvata.", "Patch entro 7 giorni.", None),
    ("h20_non_oltre_operatore_valido", "Notifica incidenti non oltre 48 ore.", "Notifica incidenti entro 2 giorni.", "supportata"),
    ("h21_non_meno_di_operatore_valido", "Passphrase di non meno di 16 caratteri.", "Passphrase di almeno 16 caratteri.", "supportata"),

    # --- Soggetti diversi ---
    ("h22_ruoli_admin_vs_utenti", "Timeout sessione amministratori entro 10 minuti.", "Timeout sessione utenti standard entro 30 minuti.", None),
    ("h23_ruoli_esterni_vs_utenti", "Accesso fornitori esterni bloccato entro 2 ore.", "Accesso dipendenti bloccato entro 24 ore.", None),
    ("h24_cadenza_settimanale_vs_mensile", "Backup settimanali conservati per 6 mesi.", "Backup mensili conservati per 12 mesi.", None),
    ("h25_criticita_alta_vs_bassa", "Patch sistemi alta criticità entro 48 ore.", "Patch sistemi bassa criticità entro 30 giorni.", None),
    ("h26_oggetti_log_vs_backup", "Conservazione log per 12 mesi.", "Conservazione backup per 3 mesi.", None),
    ("h27_sigle_diverse_ct", "CT-10 richiede rotazione chiavi entro 90 giorni.", "CT-11 richiede rotazione chiavi entro 180 giorni.", None),

    # --- Altre equivalenze / violazioni pulite ---
    ("h28_settimane_giorni", "Patch critiche entro 2 settimane.", "Patch critiche entro 14 giorni.", "supportata"),
    ("h29_minuti_ore", "Blocco sessione entro 120 minuti.", "Blocco sessione entro 2 ore.", "supportata"),
    ("h30_percentuale_violata", "Disponibilità garantita di almeno 95%.", "Disponibilità garantita di almeno 99%.", "contraddetta"),
]

# 10 nuovi casi held-out sugli identificativi (omoglifi vs caratteri reali).
CASI_ID_HELDOUT = [
    ("id01_zero_vs_O", "Riferimento CT-O14 applicato.", "Catalogo: CT-014.", "contraddetta"),
    ("id02_uno_vs_I", "Asset SRV-I09 in produzione.", "Inventario: SRV-109.", "contraddetta"),
    ("id03_uno_vs_L", "Deroga WVR-L20 approvata.", "Registro: WVR-120.", "contraddetta"),
    ("id04_cinque_vs_S", "Ticket INC-S02 chiuso.", "Log: INC-502.", "contraddetta"),
    ("id05_otto_vs_B", "Chiave HSM-B40 ruotata.", "Registro: HSM-840.", "contraddetta"),
    ("id06_due_vs_Z", "Politica POL-Z09 attiva.", "Catalogo: POL-209.", "contraddetta"),
    # Caratteri reali diversi → astensione obbligatoria (`None`)!
    ("id07_cifre_reali_diverse", "Controllo CT-014 attivo.", "Catalogo: CT-015.", None),
    ("id08_cifre_reali_asset", "Asset SRV-104 in rete.", "Inventario: SRV-109.", None),
    ("id09_lettere_reali_diverse", "Deroga WVR-12A approvata.", "Registro: WVR-12C.", None),
    ("id10_anno_diverso", "Norma DOC-2025 vigente.", "Norma DOC-2026 vigente.", None),
]


@pytest.mark.parametrize("cid,bozza,fonte,atteso", CASI_VINCOLO_HELDOUT, ids=[c[0] for c in CASI_VINCOLO_HELDOUT])
def test_grc_heldout_vincoli(cid, bozza, fonte, atteso):
    ris = R3G.valuta_vincolo_comparativo(bozza, fonte)
    esito = None if ris is None else ris["esito"]
    assert esito == atteso, f"{cid}: atteso={atteso}, ottenuto={ris}"


@pytest.mark.parametrize("cid,bozza,fonte,atteso", CASI_ID_HELDOUT, ids=[c[0] for c in CASI_ID_HELDOUT])
def test_grc_heldout_identificativi(cid, bozza, fonte, atteso):
    ris = R3G.confronta_identificativi(bozza, fonte)
    esito = None if ris is None else ris["esito"]
    assert esito == atteso, f"{cid}: atteso={atteso}, ottenuto={ris}"
