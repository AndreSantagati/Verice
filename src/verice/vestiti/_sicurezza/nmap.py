"""
Lettura deterministica dell'output di nmap incollato dall'utente (formato normale `-oN`,
anche solo le righe delle porte senza intestazioni, e «grepable» `-oG`). Non esegue nmap e non
apre connessioni: legge solo il testo.

Per ogni porta: host, porta, protocollo, stato, servizio e versione così come nmap li ha
scritti. `valuta_porta` dice se il servizio è fra quelli che di solito non dovrebbero stare
esposti (accesso remoto in chiaro, condivisione file, basi di dati, desktop remoto) e perché.
La gravità è una regola fissa sul servizio, non una prova che sia vulnerabile.
"""
import re

_HOST = re.compile(r"^Nmap scan report for (.+?)\s*$")
_PORTA = re.compile(r"^(\d{1,5})/(tcp|udp|sctp)\s+(open\|filtered|closed\|filtered|open|filtered|closed|unfiltered)"
                    r"\s+(\S+)(?:\s+(.*?))?\s*$")
_GREP_HOST = re.compile(r"^Host:\s+(\S+)(?:\s+\(([^)]*)\))?.*?\tPorts:\s+(.*?)(?:\t|$)")
_INTESTAZIONE = re.compile(r"^PORT\s+STATE\s+SERVICE\b", re.M)

# porta o nome del servizio → (etichetta, gravità, motivo, CWE, rimedio)
_CHIARO = ("CWE-319", "Sostituiscilo con una versione cifrata (SFTP/FTPS, SSH) e chiudi la porta.")
_ESPOSTO = "CWE-668"
SENSIBILI = {
    "ftp": ("FTP", "media", "trasmette credenziali e file in chiaro", *_CHIARO),
    "telnet": ("Telnet", "alta", "accesso amministrativo con credenziali in chiaro", *_CHIARO),
    "ssh": ("SSH", "bassa", "accesso amministrativo remoto esposto: va bene solo se serve davvero",
            _ESPOSTO, "Limita gli indirizzi ammessi, accetta solo chiavi e disattiva il login di root."),
    "microsoft-ds": ("SMB", "alta", "condivisione file di Windows esposta, bersaglio frequente di attacchi",
                     _ESPOSTO, "Non esporre SMB fuori dalla rete interna; disattiva SMBv1."),
    "netbios-ssn": ("NetBIOS", "media", "servizio di condivisione di Windows esposto",
                    _ESPOSTO, "Chiudilo verso l'esterno con il firewall."),
    "ms-wbt-server": ("Desktop remoto (RDP)", "alta", "desktop remoto esposto, bersaglio di tentativi di accesso",
                      _ESPOSTO, "Mettilo dietro una VPN o un gateway, con autenticazione a più fattori."),
    "vnc": ("VNC", "alta", "desktop remoto spesso senza cifratura né autenticazione robusta",
            _ESPOSTO, "Mettilo dietro una VPN o un tunnel SSH."),
    "mysql": ("MySQL", "alta", "base di dati raggiungibile in rete", _ESPOSTO,
              "Accetta connessioni solo dall'applicazione (bind locale o firewall)."),
    "postgresql": ("PostgreSQL", "alta", "base di dati raggiungibile in rete", _ESPOSTO,
                   "Accetta connessioni solo dall'applicazione (listen_addresses, pg_hba.conf, firewall)."),
    "ms-sql-s": ("SQL Server", "alta", "base di dati raggiungibile in rete", _ESPOSTO,
                 "Accetta connessioni solo dall'applicazione (firewall)."),
    "oracle-tns": ("Oracle", "alta", "base di dati raggiungibile in rete", _ESPOSTO,
                   "Accetta connessioni solo dall'applicazione (firewall)."),
    "redis": ("Redis", "alta", "archivio dati spesso senza password e con comandi pericolosi", _ESPOSTO,
              "Bind su 127.0.0.1, protected-mode attivo e una password (requirepass/ACL)."),
    "mongodb": ("MongoDB", "alta", "base di dati raggiungibile in rete, a volte senza autenticazione", _ESPOSTO,
                "Bind locale e autenticazione obbligatoria."),
    "elasticsearch": ("Elasticsearch", "alta", "indice di ricerca con i dati raggiungibile in rete", _ESPOSTO,
                      "Attiva la sicurezza di Elasticsearch e limita l'accesso con il firewall."),
    "memcached": ("Memcached", "alta", "cache senza autenticazione raggiungibile in rete", _ESPOSTO,
                  "Bind su 127.0.0.1 e disattiva UDP."),
    "docker": ("API Docker", "critica", "l'API del demone Docker esposta dà il controllo dell'host", "CWE-306",
               "Non esporre l'API senza TLS e autenticazione reciproca; usa il socket locale."),
}
PORTE = {21: "ftp", 23: "telnet", 22: "ssh", 445: "microsoft-ds", 139: "netbios-ssn", 3389: "ms-wbt-server",
         5900: "vnc", 3306: "mysql", 5432: "postgresql", 1433: "ms-sql-s", 1521: "oracle-tns", 6379: "redis",
         27017: "mongodb", 9200: "elasticsearch", 11211: "memcached", 2375: "docker"}
_ALIAS = {"smb": "microsoft-ds", "rdp": "ms-wbt-server", "postgres": "postgresql", "mssql": "ms-sql-s",
          "ms-sql": "ms-sql-s", "oracle": "oracle-tns", "mongod": "mongodb", "vnc-http": "vnc"}


def e_output_nmap(testo: str) -> bool:
    """Output di nmap: intero, grepable, o anche solo un estratto di righe delle porte
    («22/tcp open ssh OpenSSH 8.9p1») senza intestazioni. Ogni riga di porta deve stare da sola
    e avere uno stato valido: «la 22/tcp è aperta» in una frase non conta."""
    t = testo or ""
    return "Nmap scan report for" in t or bool(_INTESTAZIONE.search(t)) or \
        ("Ports:" in t and "/open/" in t and t.lstrip().startswith(("#", "Host:"))) or \
        any(_PORTA.match(r.strip()) for r in t.splitlines())


def leggi(testo: str) -> list[dict]:
    """Porte trovate nel testo: [{"host", "porta", "protocollo", "stato", "servizio", "versione", "riga"}]."""
    porte, host = [], ""
    for n, riga in enumerate((testo or "").splitlines(), 1):
        r = riga.strip()
        if m := _HOST.match(r):
            host = m[1]
            continue
        if m := _PORTA.match(r):
            porte.append({"host": host, "porta": int(m[1]), "protocollo": m[2], "stato": m[3],
                          "servizio": m[4], "versione": (m[5] or "").strip(), "riga": n})
            continue
        if m := _GREP_HOST.match(riga):
            h = m[1] + (f" ({m[2]})" if m[2] else "")
            for voce in m[3].split(", "):
                campi = voce.strip().split("/")
                if len(campi) >= 5 and campi[0].isdigit():
                    porte.append({"host": h, "porta": int(campi[0]), "protocollo": campi[2], "stato": campi[1],
                                  "servizio": campi[4] or "sconosciuto",
                                  "versione": (campi[6] if len(campi) > 6 else "").strip(), "riga": n})
    return porte


_SCRIPT = re.compile(r"^\|[_ ]?\s?([a-z][a-z0-9-]+):\s*(.*)$")
_MAC = re.compile(r"^MAC Address:\s+[0-9A-F:]{17}(?:\s+\((.+)\))?", re.I)
# Gli script la cui uscita dice che macchina è: gli altri (elenchi, cortesie) sarebbero solo rumore.
SCRIPT_IDENTITA = frozenset({"http-title", "http-server-header", "http-generator", "smb-os-discovery",
                             "rdp-ntlm-info", "ssl-cert", "snmp-info", "nbstat"})
_PULIZIA = re.compile(r"[\x00-\x1f\x7f|`<>\[\]]+")
MAX_INDIZIO = 160


def _pulito(testo: str) -> str:
    """Il testo viene dal bersaglio: una riga sola, corta, senza caratteri che cambiano il Markdown."""
    return re.sub(r"\s+", " ", _PULIZIA.sub(" ", testo or "")).strip()[:MAX_INDIZIO]


def indizi(testo: str) -> dict:
    """Ciò che nmap dice della macchina oltre alle porte, per un'uscita `-oN` su UN host:
    {"produttore", "os": [...], "dispositivi": [...], "cpe": [...], "script": [(id, testo)],
    "tempo_scaduto": bool, "porte_chiuse": bool}. `porte_chiuse`: almeno una porta ha risposto «chiusa»,
    cioè l'host c'è; se è falso e non ci sono porte aperte, l'host è rimasto muto."""
    out = {"produttore": "", "os": [], "dispositivi": [], "cpe": [], "script": [],
           "tempo_scaduto": False, "porte_chiuse": False}
    aperto = None                     # (id, [righe]) dello script in corso
    def chiudi():
        if aperto and aperto[0] in SCRIPT_IDENTITA and (t := _pulito(" ".join(aperto[1]))):
            out["script"].append((aperto[0], t))
    for riga in (testo or "").splitlines():
        r = riga.rstrip()
        if r.startswith("|"):
            if (m := _SCRIPT.match(r)) and not r.startswith("|   "):
                chiudi()
                aperto = (m[1], [m[2]])
            elif aperto:
                aperto[1].append(r.lstrip("|_ "))
            continue
        chiudi()
        aperto = None
        if m := _MAC.match(r):
            out["produttore"] = _pulito(m[1] or "")
        elif r.startswith("Service Info:"):
            for campo in r[len("Service Info:"):].split(";"):
                nome, _, valore = campo.strip().partition(":")
                chiave = {"os": "os", "oss": "os", "device": "dispositivi", "devices": "dispositivi",
                          "cpe": "cpe"}.get(nome.strip().lower())
                if chiave:
                    out[chiave] += [v for v in (_pulito(x) for x in valore.split(",")) if v]
        elif "due to host timeout" in r:
            out["tempo_scaduto"] = True
        elif re.search(r"\d+ closed (?:tcp|udp|sctp)? ?ports?|^\d+/tcp\s+closed\s", r):
            out["porte_chiuse"] = True
    chiudi()
    return out


def nome_servizio(p: dict) -> str:
    """Il nome del servizio normalizzato: minuscolo, senza «?» né «ssl/», con gli alias comuni."""
    servizio = (p.get("servizio") or "").lower().rstrip("?")
    if servizio.startswith("ssl/"):
        servizio = servizio[4:]
    return _ALIAS.get(servizio, servizio)


def chiave_sensibile(p: dict) -> str | None:
    """La voce di SENSIBILI per la porta (dal nome del servizio, o dal numero), o None."""
    servizio = nome_servizio(p)
    return servizio if servizio in SENSIBILI else PORTE.get(p.get("porta"))


def valuta_porta(p: dict) -> dict:
    """{"sensibile", "nome", "severita", "motivo", "cwe", "rimedio"} per una porta aperta."""
    servizio = nome_servizio(p)
    chiave = chiave_sensibile(p)
    if chiave and p.get("stato", "").startswith("open"):
        nome, severita, motivo, cwe, rimedio = SENSIBILI[chiave]
        return {"sensibile": True, "nome": nome, "severita": severita, "motivo": motivo, "cwe": cwe, "rimedio": rimedio}
    return {"sensibile": False, "nome": servizio or "sconosciuto", "severita": "bassa",
            "motivo": "porta aperta: verifica che il servizio serva e sia aggiornato", "cwe": "CWE-200",
            "rimedio": "Chiudi le porte che non servono; tieni aggiornati i servizi che restano."}
