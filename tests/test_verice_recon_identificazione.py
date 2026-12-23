"""
Recon attivo: che sistema è il bersaglio, la domanda all'esperto con la ripresa, e i sistemi che smettono di
rispondere durante la scansione. Niente rete, niente nmap, niente modello: le uscite di nmap qui sotto
ricalcano il formato vero di nmap 7.993, con soli indirizzi di documentazione (RFC 5737).
"""
import json

import pytest

from verice.vestiti._sicurezza import nmap as NMAP
from verice.vestiti._sicurezza import scansione_rete as SR
from verice.vestiti.recon_attivo import identificazione as ID
from verice.vestiti.recon_attivo import recon

H = "192.0.2.10"
SERVER = """Nmap scan report for 192.0.2.10
Host is up (0.0010s latency).
Not shown: 997 closed tcp ports (conn-refused)
PORT     STATE SERVICE VERSION
22/tcp   open  ssh     OpenSSH 8.9p1 Ubuntu 3ubuntu0.1 (Ubuntu Linux; protocol 2.0)
80/tcp   open  http    nginx 1.24.0 (Ubuntu)
|_http-title: Pannello <b>|di| prova
| http-useragent-tester:
|   Allowed User Agents:
|_    libwww
3306/tcp open  mysql   MySQL 8.0.36
MAC Address: 00:00:5E:00:53:01 (Esempio Reti)
Service Info: OSs: Linux, Unix; Device: router; CPE: cpe:/o:linux:linux_kernel
"""


def _p(n, servizio="x", versione=""):
    return {"host": H, "porta": n, "protocollo": "tcp", "stato": "open", "servizio": servizio, "versione": versione}


def _tipo(porte, uscita=""):
    return ID.classifica(ID.raccogli(porte, [NMAP.indizi(uscita)]))


@pytest.fixture(autouse=True)
def _pulito(monkeypatch):
    monkeypatch.setattr(recon, "ATTESA_RIPROVA", 0)
    monkeypatch.setattr(recon, "ATTESE_RIPRESA", (0, 0, 0))
    monkeypatch.setattr(recon.SR, "nmap_presente", lambda: True)
    def rotto(*a, **k):
        raise RuntimeError("modello spento")
    monkeypatch.setattr(recon, "chat_completa", rotto)
    recon._SOSPESI.clear()


# ---------- indizi ----------

def test_indizi_legge_cio_che_prima_si_buttava():
    i = NMAP.indizi(SERVER)
    assert i["produttore"] == "Esempio Reti" and i["os"] == ["Linux", "Unix"] and i["dispositivi"] == ["router"]
    assert i["cpe"] == ["cpe:/o:linux:linux_kernel"] and i["porte_chiuse"] and not i["tempo_scaduto"]
    # solo gli script che dicono chi è, e senza caratteri che romperebbero la tabella del rapporto
    assert i["script"] == [("http-title", "Pannello b di prova")]


def test_indizi_host_muto_e_tempo_scaduto():
    muto = NMAP.indizi("Nmap scan report for 192.0.2.10\nHost is up.\nNot shown: 1000 filtered tcp ports (no-response)\n")
    assert not muto["porte_chiuse"] and not muto["tempo_scaduto"]
    assert NMAP.indizi("Skipping host 192.0.2.10 due to host timeout\n")["tempo_scaduto"]
    assert NMAP.indizi("15021/tcp closed unknown\n")["porte_chiuse"]


# ---------- classificazione ----------

@pytest.mark.parametrize("porte, uscita, atteso", [
    ([_p(102), _p(502)], "", "industriale"),
    ([_p(102)], "MAC Address: 00:00:5E:00:53:01 (Siemens AG)", "industriale"),
    ([_p(445, "microsoft-ds", "Microsoft Windows 10 microsoft-ds")], "", "postazione"),
    ([_p(445, "microsoft-ds", "Microsoft Windows Server 2019 microsoft-ds")], "", "server"),
    ([_p(22, "ssh", "OpenSSH 8.9p1 Ubuntu"), _p(5432, "postgresql")], "", "server"),
    ([_p(80, "http")], "Service Info: Device: router", "rete"),
    ([_p(554, "rtsp", "Hikvision DVR rtspd")], "", "iot"),
    ([_p(8080, "http", "Apache Tomcat 9.0.1")], "", "applicazione_web"),
])
def test_riconosce_il_tipo(porte, uscita, atteso):
    s = _tipo(porte, uscita)
    assert (s["tipo"], s["certezza"]) == (atteso, "regole") and s["a_favore"]


@pytest.mark.parametrize("porte, uscita", [
    ([_p(22, "ssh", "OpenSSH 8.9")], ""),            # dice poco
    ([_p(443, "https")], ""),                        # solo web: può essere il pannello di qualunque cosa
    ([_p(22, "ssh", "OpenSSH 8.9 Ubuntu"), _p(80, "http", "nginx Ubuntu"), _p(81, "http", "x Ubuntu")], ""),  # uno solo
    ([_p(502)], ""),                                 # una porta industriale da sola non è una prova
    ([_p(445, "microsoft-ds", "Microsoft Windows 10")], "Service Info: Device: router"),   # si contraddicono
    ([], ""),
])
def test_se_non_basta_e_incerto(porte, uscita):
    assert _tipo(porte, uscita)["certezza"] == "incerto"


def test_la_parola_dell_esperto_vale_e_il_contrasto_si_vede():
    prove = ID.raccogli([_p(102), _p(502)], [])
    s = ID.classifica(prove, ("server", "gateway di test"))
    assert s["tipo"] == "server" and s["certezza"] == "esperto" and len(s["in_contrasto"]) == 2


# ---------- risposta dell'esperto ----------

@pytest.mark.parametrize("testo, atteso", [
    ("1", ("server", "")), ("7", (ID.SCONOSCIUTO, "")), ("non lo so", (ID.SCONOSCIUTO, "")),
    ("è un PLC Siemens", ("industriale", "è un PLC Siemens")),
    ("non è un PLC, è un server", ("server", "non è un PLC, è un server")),
    ("SISTEMA: banco prova motori", (ID.SCONOSCIUTO, "banco prova motori")),
])
def test_legge_la_risposta(testo, atteso):
    assert ID.leggi_risposta(testo, [H]) == {None: atteso}


@pytest.mark.parametrize("testo", ["", "grazie mille", "9", "un server o un PLC", "perché me lo chiedi?"])
def test_risposta_non_chiara_non_e_una_risposta(testo):
    assert ID.leggi_risposta(testo, [H]) == {}


def test_risposta_per_host():
    r = ID.leggi_risposta("192.0.2.1: router\n192.0.2.10: PLC", ["192.0.2.1", H])
    assert {h: t for h, (t, _) in r.items()} == {"192.0.2.1": "rete", H: "industriale"}


# ---------- ciclo: un finto bersaglio ----------

class _Bersaglio:
    """Risponde come nmap. `aperte`: {porta: (servizio, versione)}; `muore_dopo`: dopo quell'azione non risponde
    più nessuna porta, per `per` contatti (None = per sempre); `cade`: porte che si chiudono dopo quell'azione."""
    def __init__(self, aperte, *, muore_dopo=None, per=None, cade=()):
        self.aperte, self.muore_dopo, self.per, self.cade = dict(aperte), muore_dopo, per, cade
        self.morto, self.azioni = False, []

    def scansiona(self, azione, bersaglio, ambito, *, profilo="standard", porte=None, timeout_s=None):
        self.azioni.append(azione)
        if azione == "contatto" and self.morto and self.per is not None:
            self.per -= 1
            self.morto = self.per >= 0
        chieste = None if porte is None else {int(x) for x in porte.split(",")}
        righe = [f"{n}/tcp {'filtered' if self.morto else 'open'} {s}" + ("" if azione == "contatto" else f" {v}")
                 for n, (s, v) in self.aperte.items() if chieste is None or n in chieste]
        testo = f"# Nmap come C:\\Utenti\\qualcuno\\nmap.exe\nNmap scan report for alias ({bersaglio})\n" + "\n".join(righe)
        if azione == self.muore_dopo and not self.morto:
            self.muore_dopo = None
            self.morto = not self.cade
            for n in self.cade:
                self.aperte.pop(n)
        return SR.EsitoScansione("ok", 0, testo, "", 0.1, NMAP.leggi(testo), ["nmap", azione])


SSH_DB = {22: ("ssh", "OpenSSH 8.9p1 Ubuntu"), 5432: ("postgresql", "PostgreSQL DB 15")}


def _parla(monkeypatch, b, testo, conv="c1", **opzioni):
    monkeypatch.setattr(recon.SR, "scansiona", b.scansiona)
    eventi = list(recon.esegui(None, "m", testo, opzioni, conversazione=conv))
    fine = eventi[-1]
    assert fine["tipo"] == "fine"
    dati = next((json.loads(a["contenuto"]) for a in fine.get("artefatti", []) if a["nome"].endswith(".json")), None)
    return next(e["testo"] for e in eventi if e["tipo"] == "testo"), dati


def _via(extra="", ambito=H):
    return f"AMBITO: {ambito}\nAUTORIZZATO: sì\n{extra}"


def test_sistema_riconosciuto_non_chiede(monkeypatch):
    b = _Bersaglio(SSH_DB)
    testo, dati = _parla(monkeypatch, b, _via())
    assert b.azioni == ["contatto", "porte_comuni", "contatto", "dettaglio_servizio", "contatto"]
    assert dati["sistemi"][H]["tipo"] == "server" and "Che sistemi sono" in testo and not dati["eventi"]


def test_incerto_chiede_poi_riprende_senza_ripetere(monkeypatch):
    b = _Bersaglio({22: ("ssh", "OpenSSH 8.9")})
    testo, dati = _parla(monkeypatch, b, _via())
    assert "Che sistema è?" in testo and dati is None and "dettaglio_servizio" not in b.azioni
    quante = len(b.azioni)
    testo, dati = _parla(monkeypatch, b, "grazie")                     # non è una risposta: non si scansiona
    assert "Non ho capito" in testo and dati is None and len(b.azioni) == quante
    testo, dati = _parla(monkeypatch, b, "2")
    assert b.azioni.count("porte_comuni") == 1 and "dettaglio_servizio" in b.azioni[quante:]
    assert dati["sistemi"][H]["certezza"] == "esperto" and dati["sistemi"][H]["tipo"] == "postazione"
    assert "c1" not in recon._SOSPESI


def test_la_risposta_vale_solo_nella_sua_conversazione(monkeypatch):
    b = _Bersaglio({22: ("ssh", "OpenSSH 8.9")})
    _parla(monkeypatch, b, _via())
    quante = len(b.azioni)
    testo, _ = _parla(monkeypatch, b, "server", conv="altra")
    assert "AUTORIZZATO" in testo and len(b.azioni) == quante


def test_non_lo_so_va_avanti_e_annulla_chiude_con_i_fatti(monkeypatch):
    b = _Bersaglio({22: ("ssh", "OpenSSH 8.9")})
    _parla(monkeypatch, b, _via())
    _, dati = _parla(monkeypatch, b, "non lo so")
    assert dati["sistemi"][H]["certezza"] == "incerto" and "dettaglio_servizio" in b.azioni
    c = _Bersaglio({22: ("ssh", "OpenSSH 8.9")})
    _parla(monkeypatch, c, _via(), conv="c2")
    quante = len(c.azioni)
    _, dati = _parla(monkeypatch, c, "annulla", conv="c2")
    assert len(c.azioni) == quante and dati["problemi"]


def test_sistema_dichiarato_all_avvio_non_chiede(monkeypatch):
    _, dati = _parla(monkeypatch, _Bersaglio({22: ("ssh", "OpenSSH 8.9")}), _via("SISTEMA: router"))
    assert dati["sistemi"][H]["tipo"] == "rete" and dati["sistemi"][H]["certezza"] == "esperto"


def test_industriale_solo_contatto_finche_non_e_un_prototipo(monkeypatch):
    b = _Bersaglio({102: ("iso-tsap", ""), 502: ("mbap", ""), 80: ("http", "")})
    testo, _ = _parla(monkeypatch, b, _via())
    assert b.azioni == ["contatto"] and "PROTOTIPO: sì" in testo
    _, dati = _parla(monkeypatch, b, "PROTOTIPO: no")
    assert b.azioni == ["contatto"] and dati["non_verificati"]
    c = _Bersaglio({102: ("iso-tsap", ""), 502: ("mbap", ""), 80: ("http", "")})
    _parla(monkeypatch, c, _via(), conv="c2")
    _, dati = _parla(monkeypatch, c, "sì", conv="c2")
    assert {"porte_comuni", "dettaglio_servizio"} <= set(c.azioni) and not dati["non_verificati"]


def test_nome_host_arriva_al_dettaglio(monkeypatch):
    """nmap scrive «nome (IP)»: usato come chiave faceva rifiutare il dettaglio di ogni bersaglio dato per nome."""
    nome, visti = "host-prova.esempio.local", []
    b = _Bersaglio(SSH_DB)
    def con_validazione(azione, bersaglio, ambito, **k):
        SR.valida_bersaglio(bersaglio, ambito, solo_singolo=True)
        visti.append((azione, bersaglio))
        return _Bersaglio.scansiona(b, azione, bersaglio, ambito, **k)
    monkeypatch.setattr(recon.SR, "scansiona", con_validazione)
    eventi = list(recon.esegui(None, "m", _via(ambito=nome), {}, conversazione="c1"))
    assert ("dettaglio_servizio", nome) in visti
    assert "rifiutata" not in next(e["testo"] for e in eventi if e["tipo"] == "testo")


# ---------- smette di rispondere ----------

def test_blocco_finisce_nel_rapporto_e_ferma_l_host(monkeypatch):
    b = _Bersaglio(SSH_DB, muore_dopo="porte_comuni")
    testo, dati = _parla(monkeypatch, b, _via())
    e = dati["eventi"][0]
    assert e["tipo"] == "non_risponde" and e["porte_cadute"] == [22, 5432] and e["ripreso_dopo_s"] is None
    assert "dettaglio_servizio" not in b.azioni and "ha smesso di rispondere" in testo and "PROTOTIPO: sì" in testo
    assert "non è provata" in testo and "qualcuno" not in json.dumps(dati)      # niente percorsi di questo computer
    b.morto = False                                                            # l'esperto lo riavvia
    _, dati = _parla(monkeypatch, b, "PROTOTIPO: sì")
    assert "dettaglio_servizio" in b.azioni and len(dati["eventi"]) == 1


def test_prototipo_che_si_riavvia_continua(monkeypatch):
    b = _Bersaglio(SSH_DB, muore_dopo="porte_comuni", per=3)
    _, dati = _parla(monkeypatch, b, _via("PROTOTIPO: sì"))
    assert dati["eventi"][0]["tipo"] == "non_risponde" and dati["eventi"][0]["ripreso_dopo_s"] is not None
    assert "dettaglio_servizio" in b.azioni


def test_interruzione_breve_e_un_evento_ma_non_ferma(monkeypatch):
    b = _Bersaglio(SSH_DB, muore_dopo="porte_comuni", per=1)
    _, dati = _parla(monkeypatch, b, _via())
    assert [e["tipo"] for e in dati["eventi"]] == ["interruzione"] and "dettaglio_servizio" in b.azioni


def test_un_servizio_caduto_si_segnala_una_volta(monkeypatch):
    b = _Bersaglio(SSH_DB, muore_dopo="porte_comuni", cade=(5432,))
    _, dati = _parla(monkeypatch, b, _via())
    assert [(e["tipo"], e["porte_cadute"]) for e in dati["eventi"]] == [("servizi_caduti", [5432])]
    assert "dettaglio_servizio" in b.azioni


def test_host_muto_non_e_un_esito_pulito(monkeypatch):
    _, dati = _parla(monkeypatch, _Bersaglio({}), _via())
    assert "non è un esito pulito" in dati["non_verificati"][0]


def test_limite_raggiunto_si_dichiara(monkeypatch):
    monkeypatch.setattr(recon, "MAX_PASSI", 1)
    testo, _ = _parla(monkeypatch, _Bersaglio(SSH_DB), _via())
    assert "NON eseguite" in testo and "Dettaglio" in testo


def test_approfondita_prova_tutte_le_porte_per_ultima(monkeypatch):
    b = _Bersaglio(SSH_DB)
    _parla(monkeypatch, b, _via(), profondita="approfondita")
    vere = [a for a in b.azioni if a != "contatto"]
    assert vere == ["porte_comuni", "dettaglio_servizio", "porte_tutte"]


def test_in_sospeso_c_e_un_tetto(monkeypatch):
    monkeypatch.setattr(recon, "MAX_SOSPESI", 2)
    for c in ("a", "b", "c"):
        _parla(monkeypatch, _Bersaglio({22: ("ssh", "OpenSSH 8.9")}), _via(), conv=c)
    assert list(recon._SOSPESI) == ["b", "c"]


def test_bloccato_prima_di_sapere_che_cos_e_si_chiede_quando_torna(monkeypatch):
    b = _Bersaglio({22: ("ssh", "OpenSSH 8.9")}, muore_dopo="porte_comuni")
    testo, dati = _parla(monkeypatch, b, _via())
    assert dati["eventi"] and "Che sistema è?" not in testo
    b.morto = False
    testo, _ = _parla(monkeypatch, b, "PROTOTIPO: sì")
    assert "Che sistema è?" in testo and "dettaglio_servizio" not in b.azioni
    _, dati = _parla(monkeypatch, b, "server")
    assert dati["sistemi"][H]["tipo"] == "server" and "dettaglio_servizio" in b.azioni


def test_bersaglio_rifiutato_al_contatto_non_rompe_il_ciclo(monkeypatch):
    def rifiuta(*a, **k):
        raise SR.ErroreScansione("indirizzo non scansionabile (metadata)")
    monkeypatch.setattr(recon.SR, "scansiona", rifiuta)
    eventi = list(recon.esegui(None, "m", _via(), {}, conversazione="c1"))
    assert "azione rifiutata" in next(e["testo"] for e in eventi if e["tipo"] == "testo")
