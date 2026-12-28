"""Approvazione in codice: uguale solo se la frase dice le stesse cose della fonte, mai perché coincide un numero."""
import pytest

from verice import epistemic as EP
from verice.epistemic import wording as W
from verice.vestiti.grc import verifica_affermazioni as VA

FONTI = {
    "LG-02": "Control LG-02: security logs must be retained for 90 days.",
    "AC-05": "Control AC-05: privileged accounts must be reviewed by the CISO every 30 days.",
    "BK-01": "Control BK-01: backups must be encrypted within 24 hours.",
    "IR-01": "Control IR-01: incidents must be reported to the authority within 72 hours.",
    "LG-09": "Controllo LG-09: i log devono essere conservati per 12 mesi.",
    "KM-03": "Control KM-03: encryption keys must be rotated every 30 days.",
    "TS-04": "Control TS-04: test data must not be stored for more than 30 days.",
}
ALTERATE = [
    "Control LG-02: security logs must be deleted after 90 days.",
    "Control LG-02: security logs may be overwritten before 90 days.",
    "Control LG-02: security logs should be retained for 90 days.",
    "Control AC-05: privileged accounts must be reviewed by the helpdesk intern every 30 days.",
    "Control AC-05: guest accounts must be reviewed by the CISO every 30 days.",
    "Control BK-01: backups must be stored in plain text within 24 hours.",
    "Control IR-01: incidents must be reported to the authority no earlier than 72 hours.",
    "Control IR-01: reporting incidents to the authority within 72 hours is optional.",
    "Control IR-01: incidents must be reported to the authority within 72 hours and cost EUR 5000 each.",
    "Controllo LG-09: i log devono essere cancellati dopo 12 mesi.",
    "Control KM-03: user passwords must be rotated every 30 days.",
    "Control TS-04: test data must be stored for more than 30 days.",
]
FEDELI = [
    "Control LG-02: security logs must be retained for 90 days.",
    "LG-02: the security logs must be retained for 90 days.",
    "Control IR-01: incidents must be reported to the authority within 3 days.",
    "Controllo LG-09: i log devono essere conservati per un anno.",
]


def _blocchi(prefisso, nome, testi):
    return [{"id_breve": f"{prefisso}{i}", "file": nome, "testo": t} for i, t in enumerate(testi, 1)]


def _esito_grc(frase):
    r = VA.esegui_verifica_affermazioni(_blocchi("BZ", "bozza.md", [frase]), _blocchi("B", "policy.md", FONTI.values()), None)
    assert len(r["affermazioni"]) == 1
    return r["affermazioni"][0]["esito"]


@pytest.fixture(scope="module")
def store():
    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="policy.md", data="\n\n".join(FONTI.values()).encode("utf-8"))
        yield s


@pytest.mark.parametrize("frase", ALTERATE)
def test_stesso_numero_ma_altro_significato_non_si_approva(store, frase):
    assert EP.verify_claim(store, frase)["verdict"] != EP.VERDICT_VERIFIED
    assert _esito_grc(frase) != "supportata"


@pytest.mark.parametrize("frase", FEDELI)
def test_stessa_frase_con_unita_equivalente_si_approva_senza_modello(store, frase):
    assert EP.verify_claim(store, frase)["verdict"] == EP.VERDICT_VERIFIED
    assert _esito_grc(frase) == "supportata"


def test_valore_diverso_resta_un_conflitto(store):
    frase = "Control LG-02: security logs must be retained for 30 days."
    assert EP.verify_claim(store, frase)["verdict"] == EP.VERDICT_CONFLICT
    assert _esito_grc(frase) == "contraddetta"


def test_control_si_ignora_solo_davanti_a_una_sigla():
    assert not W.same_wording("Access must be revoked within 1 day.", "Access control must be revoked within 24 hours.")


def test_un_eccezione_nella_frase_accanto_impedisce_l_approvazione():
    frase = "Logs must be retained for 90 days."
    assert W.same_wording(frase, "Logs must be retained for 3 days. Keys rotate weekly. Logs must be retained for 90 days.")
    assert not W.same_wording(frase, "Logs must be retained for 90 days. This applies only to production systems.")


RIGA = "Control_ID: CT-02 | Title: Incident Triage | Threshold: 4 hours | Frequency: Daily | Status: Not enabled"


@pytest.mark.parametrize("frase,atteso", [
    ("Control CT-02 Incident Triage threshold is 240 minutes.", True),
    ("CT-02 frequency is daily.", True),
    ("CT-02 status is not enabled.", True),
    ("Control_ID: CT-02 | Threshold: 240 minutes", True),
    ("CT-02 status is enabled.", False),                      # manca il «not» della fonte
    ("CT-02 frequency is 4 hours.", False),                   # valore giusto, colonna sbagliata
    ("CT-02 threshold is not 4 hours.", False),
    ("CT-02 threshold is 4 hours for guests.", False),
    ("CT-02 threshold is daily and frequency is 4 hours.", False),
    ("CT-02 Incident Triage.", False),                        # non afferma nessun valore
    ("CT-03 threshold is 4 hours.", False),
    ("Control_ID: CT-02 | Threshold: 240 minutes | Owner: SOC", False),   # colonna che la fonte non ha
])
def test_riga_di_tabella(frase, atteso):
    assert W.row_states(frase, RIGA) is atteso


def test_una_riga_non_giudica_un_altra_riga():
    csv = ("Service,Provider,Restore time\nPayroll hosting,Acme Cloud,2 days\nEmail hosting,Acme Cloud,8 hours\n").encode()
    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="services.csv", data=csv)
        buona = EP.verify_claim(s, "Payroll hosting by Acme Cloud has a restore time of 48 hours.")
        falsa = EP.verify_claim(s, "Payroll hosting by Acme Cloud has a restore time of 8 hours.")
    assert buona["verdict"] != EP.VERDICT_CONFLICT
    assert falsa["verdict"] == EP.VERDICT_CONFLICT and "Payroll" in falsa["evidence_verbatim"]


def test_fonti_in_vigore_discordi_non_si_decidono_in_codice():
    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="a.md", data=b"Control LG-02: security logs must be retained for 90 days.", finalize=False)
        EP.compile_tier0(s, filename="b.md", data=b"Control LG-02: security logs must be retained for 30 days.")
        assert EP.verify_claim(s, "Control LG-02: security logs must be retained for 90 days.")["verdict"] == EP.VERDICT_UNKNOWN


def test_celle_con_lo_stesso_numero_e_parole_diverse_non_si_approvano():
    def tab(p, f, valore):
        return [{"id_breve": f"{p}1", "file": f, "testo": f"| Codice | Conservazione |\n| --- | --- |\n| LG-09 | {valore} |\n"}]
    esito = lambda a, b: VA.esegui_verifica_affermazioni(tab("BZ", "b.md", a), tab("B", "p.md", b), None)["affermazioni"][0]["esito"]  # noqa: E731
    assert esito("cancellare dopo 12 mesi", "conservare per 12 mesi") != "supportata"
    assert esito("conservare per 1 anno", "conservare per 12 mesi") == "supportata"
