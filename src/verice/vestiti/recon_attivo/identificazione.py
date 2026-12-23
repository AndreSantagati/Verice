"""
Che sistema è il bersaglio? Regole fisse sugli indizi raccolti da nmap, e lettura della risposta
dell'esperto quando gli indizi non bastano.

Il modello non decide il tipo: lo riceve già deciso. Ogni indizio ha un peso (3 = lo dice il sistema
stesso, 2 = tipico di quel tipo, 1 = compatibile) e resta nel rapporto, con quelli in contrasto. I pesi
e la soglia sono scelte di progetto, non misure. Se l'esperto ha detto che cos'è, vale la sua parola:
gli indizi contrari si mostrano, non la cambiano.
"""
import re

from .._sicurezza import nmap as NMAP

TIPI = {
    "server": "server",
    "postazione": "postazione di lavoro",
    "applicazione_web": "applicazione web",
    "rete": "apparato di rete",
    "iot": "dispositivo IoT o integrato",
    "industriale": "sistema industriale (PLC, HMI, SCADA)",
}
SCONOSCIUTO = "sconosciuto"
SOGLIA = 3                            # punti minimi per dirlo senza chiedere
DISTACCO = 2                          # e di quanto deve staccare il secondo tipo

# Porta → (tipo, peso, che cos'è di solito). Un numero di porta da solo non prova mai il tipo.
PORTE = {
    102: ("industriale", 2, "ISO-TSAP, usato dai PLC Siemens S7"), 502: ("industriale", 2, "Modbus/TCP"),
    1911: ("industriale", 2, "Niagara Fox"), 4911: ("industriale", 2, "Niagara Fox su TLS"),
    1962: ("industriale", 2, "PCWorx"), 2404: ("industriale", 2, "IEC 60870-5-104"),
    4840: ("industriale", 2, "OPC UA"), 9600: ("industriale", 2, "Omron FINS"),
    20000: ("industriale", 2, "DNP3"), 44818: ("industriale", 2, "EtherNet/IP"),
    554: ("iot", 2, "RTSP, flussi video"), 9100: ("iot", 2, "stampa diretta"), 631: ("iot", 1, "IPP, stampa"),
    1883: ("iot", 1, "MQTT"), 8883: ("iot", 1, "MQTT su TLS"),
    179: ("rete", 2, "BGP"), 8291: ("rete", 2, "MikroTik WinBox"), 8728: ("rete", 2, "API MikroTik"),
    23: ("rete", 1, "Telnet"),
    88: ("server", 2, "Kerberos"), 389: ("server", 2, "LDAP"), 636: ("server", 2, "LDAP su TLS"),
    25: ("server", 2, "SMTP"), 143: ("server", 2, "IMAP"), 993: ("server", 2, "IMAP su TLS"),
    2049: ("server", 2, "NFS"), 6443: ("server", 2, "API Kubernetes"), 2375: ("server", 2, "API Docker"),
    3306: ("server", 2, "MySQL"), 5432: ("server", 2, "PostgreSQL"), 1433: ("server", 2, "SQL Server"),
    1521: ("server", 2, "Oracle"), 27017: ("server", 2, "MongoDB"), 6379: ("server", 2, "Redis"),
    3389: ("postazione", 1, "desktop remoto"), 5900: ("postazione", 1, "VNC"),
}
# Le porte del primo contatto: quelle che di solito mancano fra le «porte comuni» di nmap e che dicono,
# senza -sV né script, se il bersaglio è un apparato delicato.
PORTE_CONTATTO = ",".join(str(p) for p, (t, _, _) in sorted(PORTE.items())
                          if t in ("industriale", "iot", "rete") and p != 23)
PORTE_WEB = frozenset({80, 443, 3000, 5000, 8000, 8080, 8081, 8443, 8888})

_NOMI = (
    ("industriale", re.compile(r"simatic|siemens|schneider electric|modicon|rockwell|allen[- ]bradley|omron|beckhoff"
                               r"|\bwago\b|codesys|phoenix contact|\bmoxa\b|unitronics|mitsubishi electric|tridium"
                               r"|niagara|wincc|yokogawa|\bscada\b|\bplc\b|\bhmi\b", re.I)),
    ("rete", re.compile(r"mikrotik|routeros|cisco|juniper|junos|fortinet|fortigate|fortios|ubiquiti|edgeos|pfsense"
                        r"|opnsense|openwrt|dd-wrt|tp-link|d-link|netgear|zyxel|draytek|palo alto|sonicwall"
                        r"|watchguard|fritz!?box", re.I)),
    ("iot", re.compile(r"hikvision|dahua|ip ?camera|webcam|jetdirect|laserjet|officejet|printer|espressif|esp32"
                       r"|esp8266|tasmota|shelly|sonoff|\btuya\b", re.I)),
    ("applicazione_web", re.compile(r"wordpress|drupal|joomla|tomcat|jenkins|gitlab|grafana|nextcloud|phpmyadmin", re.I)),
    ("server", re.compile(r"windows server|\besxi\b|proxmox", re.I)),
    ("postazione", re.compile(r"windows (?:xp|vista|7|8|8\.1|10|11)\b(?!.*server)", re.I)),
)
# Programmi che stanno su macchine di tipi diversi: indizi deboli, da qualunque parte vengano.
_DEBOLI = (
    ("iot", re.compile(r"busybox|dropbear|\blwip\b|goahead|\buclinux\b", re.I)),
    ("server", re.compile(r"\bsamba\b|ubuntu|debian|red hat|centos", re.I)),
)
# Il campo «Device» lo scrive nmap quando riconosce il prodotto.
_DISPOSITIVI = (
    ("rete", re.compile(r"router|switch|firewall|\bwap\b|load balancer|bridge|gateway", re.I)),
    ("iot", re.compile(r"printer|webcam|phone|voip|media device|power-device|specialized|security-misc|storage-misc", re.I)),
)


def e_web(p: dict) -> bool:
    return NMAP.nome_servizio(p).startswith("http") or p.get("porta") in PORTE_WEB


def raccogli(porte: list[dict], note: list[dict]) -> list[dict]:
    """[{"tipo", "peso", "testo"}] da porte aperte e uscite di `nmap.indizi`. Lo stesso nome visto in più punti
    (porta, intestazione, CPE) è un indizio solo, col peso più alto: ripetuto non diventa una prova."""
    visti: dict[tuple, dict] = {}

    def segna(tipo, peso, testo, chiave=None):
        k = (tipo, chiave or testo)
        if k not in visti or visti[k]["peso"] < peso:
            visti[k] = {"tipo": tipo, "peso": peso, "testo": testo}

    def cerca(testo, peso, da):
        for tipo, regola in _NOMI:
            if m := regola.search(testo or ""):
                segna(tipo, peso, f"{da}: «{m[0]}»", m[0].lower())
        for tipo, regola in _DEBOLI:
            if m := regola.search(testo or ""):
                segna(tipo, 1, f"{da}: «{m[0]}»", m[0].lower())

    for p in porte:
        n = p["porta"]
        if n in PORTE:
            tipo, peso, cosa = PORTE[n]
            segna(tipo, peso, f"porta {n} aperta ({cosa})")
        cerca(p.get("versione"), 3, f"versione dichiarata sulla porta {n}")
    if any(e_web(p) for p in porte):
        solo = all(e_web(p) for p in porte)
        segna("applicazione_web", 2 if solo else 1,
              "risponde solo su porte web" if solo else "ha anche un servizio web")
    for nota in note:
        # La scheda di rete è di chi l'ha costruita, non sempre di chi ha fatto l'apparato: peso 2.
        cerca(nota["produttore"], 2, "produttore della scheda di rete")
        for d in nota["dispositivi"]:
            for tipo, regola in _DISPOSITIVI:
                if regola.search(d):
                    segna(tipo, 3, f"nmap riconosce il dispositivo: «{d}»", d.lower())
        for testo in (*nota["os"], *nota["cpe"]):
            cerca(testo.replace("_", " "), 3, "sistema riconosciuto da nmap")
        for sid, testo in nota["script"]:
            # Titolo e certificato li scrive chi gestisce la pagina: possono citare un marchio qualsiasi.
            cerca(testo, 3 if sid in ("smb-os-discovery", "rdp-ntlm-info", "snmp-info") else 2, sid)
    return list(visti.values())


def classifica(prove: list[dict], dichiarato: tuple[str, str] | None = None) -> dict:
    """{"tipo", "certezza": "esperto"|"regole"|"incerto", "descrizione", "a_favore", "in_contrasto"}."""
    punti = {t: sum(x["peso"] for x in prove if x["tipo"] == t) for t in TIPI}
    ordine = sorted(TIPI, key=lambda t: -punti[t])
    primo = ordine[0]
    # Una pagina web ce l'hanno anche router, stampanti e PLC: non contraddice nessun altro tipo.
    secondo = next(t for t in ordine[1:] if t != "applicazione_web")
    if dichiarato:
        tipo, certezza = dichiarato[0], "esperto"
    elif punti[primo] >= SOGLIA and punti[primo] - punti[secondo] >= DISTACCO:
        tipo, certezza = primo, "regole"
    else:
        tipo, certezza = SCONOSCIUTO, "incerto"
    return {"tipo": tipo, "certezza": certezza, "descrizione": dichiarato[1] if dichiarato else "",
            "a_favore": [x["testo"] for x in prove if tipo in (x["tipo"], SCONOSCIUTO)],
            "in_contrasto": [f"{x['testo']} → {TIPI[x['tipo']]}" for x in prove
                             if tipo != SCONOSCIUTO and x["tipo"] not in (tipo, "applicazione_web") and x["peso"] >= 2]}


def forse_industriale(prove: list[dict]) -> bool:
    return any(x["tipo"] == "industriale" and x["peso"] >= 2 for x in prove)


def nome(sistema: dict) -> str:
    base = TIPI.get(sistema["tipo"], "non identificato")
    detto = sistema["descrizione"]
    return f"{base} — {detto}" if detto and detto.lower() not in base.lower() else base


# ---------- la risposta dell'esperto ----------

_PAROLE = (
    ("industriale", re.compile(r"\bplc\b|\bhmi\b|scada|industrial|\brtu\b|\bdcs\b", re.I)),
    ("rete", re.compile(r"router|switch|firewall|access point|apparato di rete|gateway", re.I)),
    ("iot", re.compile(r"\biot\b|telecamera|webcam|stampante|sensore|integrato|embedded|centralina", re.I)),
    ("applicazione_web", re.compile(r"applicazione web|web ?app|\bsito\b|portale", re.I)),
    ("postazione", re.compile(r"postazione|desktop|laptop|portatile|notebook|\bpc\b|workstation", re.I)),
    ("server", re.compile(r"\bserver\b", re.I)),
)
_NEGATO = re.compile(r"\bnon\s+(?:è|e'|sono|si tratta di)\s+[^,.;]+", re.I)
_NON_SO = re.compile(r"\bnon (?:lo )?so\b|sconosciut|\bboh\b", re.I)
_RIGA_SISTEMA = re.compile(r"^(?:SISTEMA|SYSTEM)\s*:\s*(.+)$", re.I)
_RIGA_COMANDO = re.compile(r"^(?:AMBITO|BERSAGLIO|SCOPE|TARGET|AUTORIZZATO|AUTHORIZED|PROTOTIPO|PROTOTYPE)\s*:", re.I)


def _interpreta(testo: str, esplicito: bool) -> tuple[str, str] | None:
    """(tipo, descrizione) o None se non si capisce. `esplicito`: l'esperto ha scritto «SISTEMA:» o
    «<host>:», quindi anche una descrizione fuori elenco è una risposta."""
    t = NMAP._pulito(testo)
    if t.isdigit():
        scelte = list(TIPI)
        n = int(t)
        return (scelte[n - 1], "") if 1 <= n <= len(scelte) else (SCONOSCIUTO, "") if n == len(scelte) + 1 else None
    trovati = {tipo for tipo, regola in _PAROLE if regola.search(_NEGATO.sub(" ", t))}
    if len(trovati) == 1:
        return trovati.pop(), t
    if not trovati and _NON_SO.search(t):
        return SCONOSCIUTO, ""
    return (SCONOSCIUTO, t) if esplicito and t else None


def leggi_risposta(testo: str, ospiti: list[str], *, libera: bool = True) -> dict:
    """{host o None: (tipo, descrizione)}: None vale per tutti gli host incerti. Vuoto = non capito.
    `libera=False` (primo messaggio): contano solo le righe «SISTEMA:»."""
    out: dict = {}
    for riga in (testo or "").splitlines():
        r = riga.strip()
        if not r or _RIGA_COMANDO.match(r):
            continue
        m = _RIGA_SISTEMA.match(r)
        if m:
            r = m[1].strip()
        elif not libera:
            continue
        host = next((h for h in ospiti if r.lower().startswith(h.lower()) and r[len(h):].lstrip()[:1] == ":"), None)
        if host:
            r = r[len(host):].lstrip()[1:].strip()
        if (esito := _interpreta(r, bool(m or host))) and host not in out:
            out[host] = esito
    return out


def domanda(incerti: dict[str, dict]) -> str:
    """La domanda breve all'esperto: {host: sistema} → testo."""
    r = ["### Che sistema è?",
         "Prima di approfondire devo sapere che cosa sto scansionando, e gli indizi non bastano:", ""]
    for h, s in incerti.items():
        r.append(f"- **{h}**: " + ("; ".join(s["a_favore"]) or "nessun indizio utile"))
    r += ["", "Rispondi con un numero o a parole:", ""]
    r += [f"{i}. {n}" for i, n in enumerate([*TIPI.values(), "non lo so"], 1)]
    if len(incerti) > 1:
        r += ["", f"La risposta vale per tutti gli host elencati. Per distinguerli, una riga ciascuno: "
                  f"`{next(iter(incerti))}: server`."]
    return "\n".join(r)
