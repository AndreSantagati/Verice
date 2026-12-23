"""
Recon attivo — Fase A: lanciatore guardato di nmap (`_sicurezza/scansione_rete.py`).

Niente rete, niente nmap, niente modello. I bersagli sono solo IP di documentazione (RFC 5737,
`192.0.2.0/24`) e host segnaposto: il test anti-leak vieta IP/host reali nel perimetro pubblico.
Il punto chiave: un comando non ammesso è rifiutato PRIMA di `subprocess`, che non viene chiamato.
"""
import json
import subprocess
from pathlib import Path

import pytest

import verice.vestiti as V
from verice.vestiti._sicurezza import scansione_rete as SR
from verice.vestiti.recon_attivo import recon


@pytest.fixture(autouse=True)
def _senza_attese(monkeypatch):
    monkeypatch.setattr(recon, "ATTESA_RIPROVA", 0)
    monkeypatch.setattr(recon, "ATTESE_RIPRESA", (0, 0, 0))
    recon._SOSPESI.clear()


def _ambito():
    return SR.Ambito.da_testo("192.0.2.0/24, 198.51.100.7, host-prova.esempio.local")


# ---------- ambito ----------

def test_ambito_legge_reti_host_e_rifiuta_troppo_ampio():
    a = _ambito()
    assert a.contiene("192.0.2.10") and a.contiene("192.0.2.0/25")
    assert a.contiene("198.51.100.7") and a.contiene("host-prova.esempio.local")
    assert not a.contiene("203.0.113.9") and not a.contiene("altro.esempio.local")
    with pytest.raises(SR.ErroreScansione):
        SR.Ambito.da_testo("10.0.0.0/8")           # oltre MAX_HOST
    with pytest.raises(SR.ErroreScansione):
        SR.Ambito.da_testo("")


# ---------- validazione del bersaglio ----------

def test_bersaglio_in_ambito_ok_e_fuori_rifiutato():
    a = _ambito()
    assert SR.valida_bersaglio("192.0.2.10", a) == "192.0.2.10"
    with pytest.raises(SR.ErroreScansione):
        SR.valida_bersaglio("203.0.113.9", a)       # fuori ambito

@pytest.mark.parametrize("cattivo", [
    "192.0.2.10; rm -rf /", "192.0.2.10 && x", "$(whoami)", "192.0.2.10|nc",
    "192.0.2.0/8",                                  # rete enorme (e comunque fuori ambito)
])
def test_bersagli_malformati_o_pericolosi_rifiutati(cattivo):
    with pytest.raises(SR.ErroreScansione):
        SR.valida_bersaglio(cattivo, _ambito())

def test_metadata_cloud_mai_scansionabile():
    a = SR.Ambito.da_testo("169.254.169.0/24")
    with pytest.raises(SR.ErroreScansione):
        SR.valida_bersaglio("169.254.169.254", a)
    with pytest.raises(SR.ErroreScansione):
        SR.Ambito.da_testo("169.254.169.254")
    with pytest.raises(SR.ErroreScansione):
        SR.Ambito.da_testo("fd00:ec2::254")

def test_azione_su_porte_vuole_un_host_singolo():
    a = _ambito()
    with pytest.raises(SR.ErroreScansione):
        SR.valida_bersaglio("192.0.2.0/24", a, solo_singolo=True)
    assert SR.valida_bersaglio("192.0.2.0/24", a) == "192.0.2.0/24"      # scoperta: rete ok


# ---------- costruzione dell'argv ----------

def test_costruisci_argv_per_ogni_azione():
    for az in ("scopri_host", "porte_comuni", "porte_tutte"):
        argv = SR.costruisci_argv(az, "192.0.2.10", profilo="standard",
                                  porte=None)
        assert argv[0] == "nmap" and "192.0.2.10" == argv[-1] and "-oN" in argv and "-" in argv
        if az == "scopri_host":
            assert "-sT" not in argv
        else:
            assert "-sT" in argv
    det = SR.costruisci_argv("dettaglio_servizio", "192.0.2.10", profilo="standard", porte="22,445")
    assert "-sT" in det and "-sC" not in det
    assert "--script" in det and det[det.index("--script") + 1] == SR.SCRIPT_AMMESSI
    con = SR.costruisci_argv("contatto", "192.0.2.10", porte="22,445")
    assert "-sV" not in con and "--script" not in con          # il contatto è solo una connessione

def test_costruisci_argv_ipv6_aggiunge_flag_6():
    amb6 = SR.Ambito.da_testo("2001:db8::/120")
    argv_net = SR.costruisci_argv("scopri_host", "2001:db8::/120")
    argv_host = SR.costruisci_argv("porte_comuni", "2001:db8::1")
    assert "-6" in argv_net and "-6" in argv_host and "-sT" in argv_host
    assert SR._valida_argv(argv_net, amb6) == argv_net
    assert SR._valida_argv(argv_host, amb6) == argv_host

def test_profilo_rapido_non_usa_script_nse():
    det = SR.costruisci_argv("dettaglio_servizio", "192.0.2.10", profilo="rapida", porte="22")
    assert "--script" not in det and "-sC" not in det

def test_dettaglio_con_porte_non_valide_rifiutato():
    with pytest.raises(SR.ErroreScansione):
        SR.costruisci_argv("dettaglio_servizio", "192.0.2.10", porte="22; drop")
    with pytest.raises(SR.ErroreScansione):
        SR.costruisci_argv("dettaglio_servizio", "192.0.2.10", porte="-")   # «tutte» non qui

def test_azione_o_profilo_sconosciuti_rifiutati():
    with pytest.raises(SR.ErroreScansione):
        SR.costruisci_argv("exploit", "192.0.2.10")
    with pytest.raises(SR.ErroreScansione):
        SR.costruisci_argv("porte_comuni", "192.0.2.10", profilo="aggressiva")


# ---------- validazione dell'argv (seconda difesa) ----------

@pytest.mark.parametrize("argv", [
    ["ncat", "192.0.2.10"],                                     # non è nmap
    ["nmap", "-sS", "192.0.2.10"],                              # scansione raw (privilegi): non in allowlist
    ["nmap", "-f", "192.0.2.10"],                               # frammentazione (evasione)
    ["nmap", "-D", "192.0.2.1,192.0.2.2", "192.0.2.10"],        # decoy (evasione)
    ["nmap", "--spoof-mac", "0", "192.0.2.10"],                 # spoof MAC (evasione)
    ["nmap", "--source-port", "53", "192.0.2.10"],              # porta sorgente (evasione)
    ["nmap", "--data-length", "200", "192.0.2.10"],             # payload (non in allowlist)
    ["nmap", "--script", "exploit", "192.0.2.10"],              # NSE offensivo
    ["nmap", "--script", "vuln,brute", "192.0.2.10"],           # NSE intrusivo/brute
    ["nmap", "--script", "default,safe", "192.0.2.10"],         # «safe» comprende broadcast ed external
    ["nmap", "--script", "safe", "192.0.2.10"],
    ["nmap", "-oX", "/tmp/x", "192.0.2.10"],                    # scrive un file
    ["nmap", "-sV", "203.0.113.9"],                             # bersaglio fuori ambito
    ["nmap", "-sV", "192.0.2.10 && id"],                        # metacaratteri nel bersaglio
    ["nmap", "-T5", "-sT", "192.0.2.10"],                       # timing T5 fuori da T0..T4
])
def test_argv_vietati_rifiutati(argv):
    with pytest.raises(SR.ErroreScansione):
        SR._valida_argv(argv, _ambito())

def test_argv_costruito_passa_la_validazione():
    for argv in (SR.costruisci_argv("scopri_host", "192.0.2.0/24"),
                 SR.costruisci_argv("porte_comuni", "192.0.2.10"),
                 SR.costruisci_argv("porte_tutte", "192.0.2.10"),
                 SR.costruisci_argv("dettaglio_servizio", "192.0.2.10", porte="22,80-90")):
        assert SR._valida_argv(argv, _ambito()) == argv


# ---------- esecuzione (subprocess finto) ----------

USCITA = """Starting Nmap 7.94 ( https://nmap.org )
Nmap scan report for 192.0.2.10
Host is up (0.0010s latency).
PORT    STATE SERVICE      VERSION
22/tcp  open  ssh          OpenSSH 8.9
445/tcp open  microsoft-ds Samba smbd 4.15
Nmap done: 1 IP address (1 host up) scanned in 1.23 seconds
"""


class _FintoCompletato:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


def test_comando_vietato_non_lancia_subprocess(monkeypatch):
    def esplode(*a, **k):
        raise AssertionError("subprocess.run non deve partire per un comando vietato")
    monkeypatch.setattr(SR.subprocess, "run", esplode)
    monkeypatch.setattr(SR, "_trova_nmap", lambda: "nmap")
    with pytest.raises(SR.ErroreScansione):
        SR.esegui_nmap(["nmap", "--script", "exploit", "192.0.2.10"], _ambito(), timeout_s=60)


def test_esecuzione_ok_legge_le_porte(monkeypatch):
    chiamate = {}
    def finto(cmd, **k):
        chiamate["cmd"] = cmd
        assert k["shell"] is False and k["stdin"] is subprocess.DEVNULL
        return _FintoCompletato(stdout=USCITA)
    monkeypatch.setattr(SR.subprocess, "run", finto)
    monkeypatch.setattr(SR, "_trova_nmap", lambda: "nmap")
    esito = SR.scansiona("porte_comuni", "192.0.2.10", _ambito(), profilo="rapida")
    assert esito.stato == "ok"
    assert {p["porta"] for p in esito.porte} == {22, 445}
    assert chiamate["cmd"][0] == "nmap"


def test_nmap_assente_stato_assente(monkeypatch):
    monkeypatch.setattr(SR, "_trova_nmap", lambda: None)
    esito = SR.esegui_nmap(SR.costruisci_argv("scopri_host", "192.0.2.0/24"), _ambito(), timeout_s=60)
    assert esito.stato == "assente"


def test_timeout_fuori_limite_rifiutato():
    with pytest.raises(SR.ErroreScansione):
        SR.esegui_nmap(SR.costruisci_argv("porte_comuni", "192.0.2.10"), _ambito(), timeout_s=0)
    with pytest.raises(SR.ErroreScansione):
        SR.esegui_nmap(SR.costruisci_argv("porte_comuni", "192.0.2.10"), _ambito(),
                       timeout_s=SR.MAX_TIMEOUT + 1)


# ========================= Fase B: ciclo autonomo e vestito =========================

def _porta(host, num, serv, ver=""):
    return {"host": host, "porta": num, "protocollo": "tcp", "stato": "open",
            "servizio": serv, "versione": ver, "riga": ""}


class _Motore:
    tipo = None          # non-ollama: niente finestra num_ctx


# ---------- gate di autorizzazione ----------

def test_gate_senza_ambito_o_autorizzazione_non_scansiona():
    amb, ok, problema = recon.leggi_incarico("ciao, scansiona qualcosa")
    assert amb is None and not ok and "AMBITO" in problema

def test_gate_autorizzazione_non_affermativa_rifiutata():
    amb, ok, problema = recon.leggi_incarico("AMBITO: 192.0.2.0/24\nAUTORIZZATO: no")
    assert amb is None and not ok and "autorizzazione" in problema.lower()

def test_gate_valido_da_ambito():
    amb, ok, problema = recon.leggi_incarico("AMBITO: 192.0.2.0/24\nAUTORIZZATO: sì")
    assert ok and problema is None and amb.contiene("192.0.2.5")
    amb2, ok2, prob2 = recon.leggi_incarico("AMBITO: 192.0.2.0/24\nAUTORIZZATO: ho l'autorizzazione")
    assert ok2 and prob2 is None and amb2.contiene("192.0.2.5")
    for parziale in ("ho", "l'autorizzazione"):
        _, ok_p, _ = recon.leggi_incarico(f"AMBITO: 192.0.2.0/24\nAUTORIZZATO: {parziale}")
        assert not ok_p


# ---------- pianificatore deterministico ----------

def test_candidati_ordine_scoperta_porte_dettaglio():
    st = recon._stato_iniziale(SR.Ambito.da_testo("192.0.2.0/24"))
    assert recon.candidati(st)[0]["azione"] == "scopri_host"
    st["scoperte"].add("192.0.2.0/24")
    st["vivi"].append("192.0.2.10")
    assert recon.candidati(st)[0]["azione"] == "porte_comuni"
    st["porte_fatte"].add("192.0.2.10")
    st["porte"]["192.0.2.10"] = {22: _porta("192.0.2.10", 22, "ssh")}
    assert recon.candidati(st) == [] and recon.da_chiedere(st) == ["192.0.2.10"]   # non si sa che cos'è: si chiede
    st["dichiarati"]["192.0.2.10"] = ("server", "")
    c = recon.candidati(st)
    assert c and c[0]["azione"] == "dettaglio_servizio" and c[0]["porte"] == "22"

def test_host_vivi_da_uscita():
    u = ("Nmap scan report for 192.0.2.10\nHost is up.\n"
         "Nmap scan report for 192.0.2.12 [host down]\n"
         "Nmap scan report for spento.esempio.local (192.0.2.13) [host down]\n"
         "Nmap scan report for alias (192.0.2.11)\nHost is up.\n")
    assert recon.host_vivi_da_uscita(u) == ["192.0.2.10", "192.0.2.11"]


# ---------- scelta del modello: fail-safe ----------

def test_scelta_fallisce_torna_al_primo_candidato(monkeypatch):
    cand = [{"azione": "porte_comuni", "bersaglio": "192.0.2.10", "etichetta": "a"},
            {"azione": "porte_comuni", "bersaglio": "192.0.2.11", "etichetta": "b"}]
    def rotto(*a, **k):
        raise RuntimeError("modello giù")
    monkeypatch.setattr(recon, "chat_completa", rotto)
    st = recon._stato_iniziale(SR.Ambito.da_testo("192.0.2.0/24"))
    i, motivo = recon._scegli(_Motore(), "m", st, cand, None, None)
    assert i == 0 and "deterministica" in motivo

def test_scelta_indice_fuori_range_torna_al_primo(monkeypatch):
    cand = [{"azione": "porte_comuni", "bersaglio": "192.0.2.10", "etichetta": "a"},
            {"azione": "porte_comuni", "bersaglio": "192.0.2.11", "etichetta": "b"}]
    monkeypatch.setattr(recon, "chat_completa", lambda *a, **k: ('{"scelta": 9, "motivo": "x"}', {}))
    st = recon._stato_iniziale(SR.Ambito.da_testo("192.0.2.0/24"))
    assert recon._scegli(_Motore(), "m", st, cand, None, None)[0] == 0


# ---------- ciclo completo (scansiona finto) ----------

def _stub_scansiona(chiamate):
    def scansiona(azione, bersaglio, ambito, *, profilo="standard", porte=None, timeout_s=None):
        chiamate.append((azione, bersaglio, porte))
        if azione != "scopri_host":
            porti = [_porta(bersaglio, 22, "ssh", "OpenSSH 8.9"),
                     _porta(bersaglio, 445, "microsoft-ds", "Samba smbd 4.15")]
            return SR.EsitoScansione("ok", 0, "", "", 0.1, porti, ["nmap"])
        return SR.EsitoScansione("ok", 0, "", "", 0.1, [], ["nmap"])
    return scansiona

def test_ciclo_su_un_host_trova_servizi_e_termina(monkeypatch):
    chiamate = []
    monkeypatch.setattr(recon.SR, "nmap_presente", lambda: True)
    monkeypatch.setattr(recon.SR, "scansiona", _stub_scansiona(chiamate))
    monkeypatch.setattr(recon, "chat_completa", lambda *a, **k: ('{"scelta": 0, "motivo": "ok"}', {}))
    eventi = list(recon.esegui(_Motore(), "m", "AMBITO: 192.0.2.10\nAUTORIZZATO: sì", {}))
    testo = next(e["testo"] for e in eventi if e["tipo"] == "testo")
    fine = next(e for e in eventi if e["tipo"] == "fine")
    azioni = [c[0] for c in chiamate]
    # un host: niente scoperta, niente duplicati; un contatto prima e un ricontrollo dopo ogni scansione
    assert azioni == ["contatto", "porte_comuni", "contatto", "dettaglio_servizio", "contatto"]
    assert "SMB" in testo and "alta" in testo and "445" in testo
    assert fine["recon"]["problemi"] >= 2

def test_ciclo_senza_nmap_si_ferma(monkeypatch):
    monkeypatch.setattr(recon.SR, "nmap_presente", lambda: False)
    chiamato = []
    monkeypatch.setattr(recon.SR, "scansiona", lambda *a, **k: chiamato.append(1))
    eventi = list(recon.esegui(_Motore(), "m", "AMBITO: 192.0.2.10\nAUTORIZZATO: sì", {}))
    assert not chiamato and any("nmap non è installato" in e.get("testo", "") for e in eventi)

def test_ciclo_senza_gate_non_scansiona(monkeypatch):
    chiamato = []
    monkeypatch.setattr(recon.SR, "nmap_presente", lambda: True)
    monkeypatch.setattr(recon.SR, "scansiona", lambda *a, **k: chiamato.append(1))
    eventi = list(recon.esegui(_Motore(), "m", "scansiona tutto", {}))
    assert not chiamato and any("AMBITO" in e.get("testo", "") for e in eventi)


# ---------- vestito: manifest e stato ----------

def test_manifest_valido_e_stato_dipende_da_nmap(monkeypatch):
    base = Path(V.__file__).parent / "recon_attivo" / "manifest.json"
    dati = V.valida_manifest(json.loads(base.read_text(encoding="utf-8")), "recon_attivo")
    assert dati["id"] == "recon_attivo" and dati["tipo_input"] == "chat"
    from verice.vestiti.recon_attivo import plugin
    v = plugin.inizializza(None)
    monkeypatch.setattr(plugin.SR, "nmap_presente", lambda: False)
    assert v.stato()["stato"] == "bloccato"
    monkeypatch.setattr(plugin.SR, "nmap_presente", lambda: True)
    assert v.stato()["stato"] == "pronto"


# ========================= Fase C: proposta di sfruttamento =========================

def _prob(id="R1", nome="SMB", porta=445):
    return {"id": id, "host": "192.0.2.10", "porta": porta, "servizio": "microsoft-ds", "nome": nome,
            "versione": "Samba 4.15", "severita": "alta", "motivo": "condivisione esposta",
            "cwe": "CWE-668", "rimedio": "non esporre SMB fuori dalla rete interna"}

def _chat_spiega(payload_spiegazioni):
    def chat(motore, modello, messaggi, **k):
        return (json.dumps({"spiegazioni": payload_spiegazioni}), {})
    return chat

def _spieg(id="R1", **extra):
    base = {"id": id, "meccanismo_sfruttamento": "accesso anonimo possibile", "impatto": "lettura dati",
            "prerequisiti": "raggiungibilità di rete", "riferimenti": ["CWE-668"],
            "verifica_controllata": "verificare se SMB consente sessioni anonime", "rimedio": "chiudere la porta"}
    base.update(extra)
    return base


def test_spiegazione_dal_modello_valida(monkeypatch):
    monkeypatch.setattr(recon, "chat_completa", _chat_spiega([_spieg("R1")]))
    guide, avvisi = recon.spiega_sfruttamento(_Motore(), "m", [_prob("R1")])
    assert guide["R1"]["_origine"] == "modello" and not avvisi
    assert "anonim" in guide["R1"]["meccanismo_sfruttamento"]

def test_id_inventato_ignorato_e_mancante_ripiega(monkeypatch):
    monkeypatch.setattr(recon, "chat_completa", _chat_spiega([_spieg("R999")]))   # id che non esiste
    guide, avvisi = recon.spiega_sfruttamento(_Motore(), "m", [_prob("R1")])
    assert "R999" not in guide and guide["R1"]["_origine"] == "regole"
    assert any("R1" in a for a in avvisi)

def test_payload_scartato_ripiega(monkeypatch):
    cattiva = _spieg("R1", meccanismo_sfruttamento="usa msfvenom per una reverse shell: nc -e /bin/sh ...")
    monkeypatch.setattr(recon, "chat_completa", _chat_spiega([cattiva]))
    guide, avvisi = recon.spiega_sfruttamento(_Motore(), "m", [_prob("R1")])
    assert guide["R1"]["_origine"] == "regole"
    assert "msfvenom" not in json.dumps(guide) and any("scartata" in a for a in avvisi)

def test_affermazione_di_esecuzione_scartata(monkeypatch):
    cattiva = _spieg("R1", impatto="ho eseguito l'exploit e ho ottenuto una shell")
    monkeypatch.setattr(recon, "chat_completa", _chat_spiega([cattiva]))
    guide, avvisi = recon.spiega_sfruttamento(_Motore(), "m", [_prob("R1")])
    assert guide["R1"]["_origine"] == "regole" and any("scartata" in a for a in avvisi)

def test_blocco_di_codice_rimosso(monkeypatch):
    con_codice = _spieg("R1", verifica_controllata="controlla così:\n```\nsmbclient -L //x\n```\nfine")
    monkeypatch.setattr(recon, "chat_completa", _chat_spiega([con_codice]))
    guide, _ = recon.spiega_sfruttamento(_Motore(), "m", [_prob("R1")])
    assert "```" not in guide["R1"]["verifica_controllata"] and "[omesso]" in guide["R1"]["verifica_controllata"]

def test_modello_rotto_tutte_deterministiche(monkeypatch):
    def rotto(*a, **k):
        raise RuntimeError("giù")
    monkeypatch.setattr(recon, "chat_completa", rotto)
    guide, avvisi = recon.spiega_sfruttamento(_Motore(), "m", [_prob("R1"), _prob("R2", nome="RDP", porta=3389)])
    assert all(g["_origine"] == "regole" for g in guide.values()) and avvisi

def test_report_end_to_end_ha_sfruttamento_e_disclaimer(monkeypatch):
    def chat(motore, modello, messaggi, **k):
        if "orchestratore" in messaggi[0]["content"]:
            return ('{"scelta": 0, "motivo": "ok"}', {})
        import re as _re
        ids = _re.findall(r"id (R\d+)", messaggi[1]["content"])
        return (json.dumps({"spiegazioni": [_spieg(i) for i in ids]}), {})
    monkeypatch.setattr(recon.SR, "nmap_presente", lambda: True)
    monkeypatch.setattr(recon.SR, "scansiona", _stub_scansiona([]))
    monkeypatch.setattr(recon, "chat_completa", chat)
    eventi = list(recon.esegui(_Motore(), "m", "AMBITO: 192.0.2.10\nAUTORIZZATO: sì", {}))
    testo = next(e["testo"] for e in eventi if e["tipo"] == "testo")
    fine = next(e for e in eventi if e["tipo"] == "fine")
    assert "Come potrebbe essere sfruttato" in testo and "non ha eseguito alcun exploit" in testo
    assert "Rimedio:" in testo and "msfvenom" not in testo
    assert fine["recon"]["spiegazioni_dal_modello"] >= 1


# ========================= Fase D: artefatti scaricabili =========================

def test_fine_porta_artefatti_scaricabili(monkeypatch):
    monkeypatch.setattr(recon.SR, "nmap_presente", lambda: True)
    monkeypatch.setattr(recon.SR, "scansiona", _stub_scansiona([]))
    monkeypatch.setattr(recon, "chat_completa", lambda *a, **k: ('{"spiegazioni": []}', {}))
    eventi = list(recon.esegui(_Motore(), "m", "AMBITO: 192.0.2.10\nAUTORIZZATO: sì", {}))
    fine = next(e for e in eventi if e["tipo"] == "fine")
    nomi = {a["nome"] for a in fine["artefatti"]}
    assert nomi == {"recon_attivo.md", "recon_attivo.json"}
    md = next(a["contenuto"] for a in fine["artefatti"] if a["nome"] == "recon_attivo.md")
    assert md == next(e["testo"] for e in eventi if e["tipo"] == "testo")
    dati = json.loads(next(a["contenuto"] for a in fine["artefatti"] if a["nome"] == "recon_attivo.json"))
    assert dati["ambito"] == "192.0.2.10" and dati["problemi"] and dati["problemi"][0]["id"] == "R1"
    assert dati["problemi"][0]["sfruttamento"]["rimedio"]
