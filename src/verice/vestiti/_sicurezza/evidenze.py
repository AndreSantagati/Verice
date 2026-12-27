"""
Analizzatore deterministico delle evidenze del Penetration Tester: estrae fatti certi dal testo
dell'utente PRIMA che lo legga il modello, senza inventare niente e senza aprire connessioni.

- Output di nmap: porte, protocolli, servizi e versioni come nmap li ha scritti, con i servizi
  sensibili segnalati da una regola fissa (`vestiti/_sicurezza/nmap.py`).
- Header HTTP incollati: presenza e valori delle protezioni principali (HSTS, CSP,
  X-Content-Type-Options, X-Frame-Options, Referrer-Policy), attributi dei cookie (HttpOnly,
  Secure, SameSite), header che dichiarano versioni (Server, X-Powered-By…), CORS aperto.
  I VALORI dei cookie non si conservano: sono credenziali di sessione.
- Endpoint, URL, indirizzi e tecnologie citate.

Ogni fatto porta etichette («porta:445», «header_mancante:csp», «id_nel_percorso»…) che
scelgono le voci della checklist da mettere in cima. Le «osservazioni» sono i rischi che si
vedono già dalle evidenze, con una gravità da regola fissa: indizi da verificare, non prove.
"""
import re
from urllib.parse import urlsplit

from . import nmap as NMAP

ORDINE_SEVERITA = {"critica": 0, "alta": 1, "media": 2, "bassa": 3}

HEADER_NOTI = {
    "server", "date", "content-type", "content-length", "set-cookie", "cache-control", "strict-transport-security",
    "content-security-policy", "content-security-policy-report-only", "x-content-type-options", "x-frame-options",
    "referrer-policy", "permissions-policy", "x-powered-by", "x-aspnet-version", "x-aspnetmvc-version", "location",
    "access-control-allow-origin", "access-control-allow-credentials", "access-control-allow-methods", "vary", "etag",
    "connection", "keep-alive", "transfer-encoding", "pragma", "expires", "last-modified", "x-xss-protection",
    "cross-origin-opener-policy", "cross-origin-resource-policy", "cross-origin-embedder-policy", "www-authenticate",
    "x-request-id", "x-runtime", "x-generator", "via", "age", "accept-ranges", "allow", "alt-svc",
}
_RIGA_HEADER = re.compile(r"^\s*([A-Za-z][A-Za-z0-9-]{1,60}):[ \t]*(.*?)\s*$")
_STATO_HTTP = re.compile(r"^\s*HTTP/\d(?:\.\d)?\s+\d{3}\b", re.M)
_METODO = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|TRACE)\s+((?:https?://|/)[^\s\"'<>`]*)")
_URL = re.compile(r"\bhttps?://[^\s<>\"'`)\]]+")
_PERCORSO = re.compile(r"(?<![\w/.:=-])(/(?:[A-Za-z0-9_\-{}.:~%@]+/?)+(?:\?[^\s\"'<>`]*)?)")
_IP = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:/(?:3[0-2]|[12]?\d))?\b")
_TECNOLOGIE = {"nginx": "nginx", "apache": "Apache", "iis": "IIS", "tomcat": "Tomcat", "php": "PHP",
               "wordpress": "WordPress", "drupal": "Drupal", "django": "Django", "flask": "Flask", "fastapi": "FastAPI",
               "express": "Express", "node.js": "Node.js", "spring": "Spring", "asp.net": "ASP.NET", "laravel": "Laravel",
               "rails": "Ruby on Rails", "react": "React", "angular": "Angular", "vue": "Vue", "jquery": "jQuery",
               "graphql": "GraphQL", "jwt": "JWT", "oauth": "OAuth", "openapi": "OpenAPI", "swagger": "Swagger",
               "kubernetes": "Kubernetes", "docker": "Docker", "mysql": "MySQL", "postgres": "PostgreSQL",
               "redis": "Redis", "mongodb": "MongoDB", "elasticsearch": "Elasticsearch", "cloudflare": "Cloudflare"}
_PARAMETRI_URL = re.compile(r"[?&](url|uri|redirect|redirect_uri|next|callback|webhook|dest|target|return|returnurl)=", re.I)
_AUTORIZZAZIONE = re.compile(
    r"(autorizzazion|autorizzat|incarico|contratto|rules of engagement|regole d'ingaggio|perimetro concordato|"
    r"di mia propriet|di nostra propriet|mio server|miei server|nostro server|nostri server|laboratorio|\blab\b|\bctf\b|"
    r"hack ?the ?box|tryhackme|ambiente di (?:test|prova|collaudo)|staging)", re.I)
RIMEDIO_HSTS = "Inviare Strict-Transport-Security con max-age di almeno 15552000 (180 giorni)."
SESSIONE = re.compile(r"(sess|sid|auth|token|jwt|login|remember)", re.I)
MAX_ENDPOINT = 200
HOST_DEGLI_STRUMENTI = {"nmap.org", "cwe.mitre.org", "bandit.readthedocs.io", "owasp.org"}


def _osservazione(id, titolo, severita, cwe, dettaglio, fonte, rimedio) -> dict:
    """«dettaglio» è il rischio che si vede dalle evidenze; «rimedio» è un CONSIGLIO, non lo
    stato del bersaglio: tenerli separati evita che il modello legga «password (requirepass)»
    come una configurazione già presente."""
    return {"id": id, "titolo": titolo, "severita": severita, "cwe": cwe, "dettaglio": dettaglio, "rimedio": rimedio,
            "fonte": fonte}


# ---------- header HTTP ----------

def leggi_header(testo: str) -> list[tuple[str, str]] | None:
    """Le righe header del testo, o None se non c'è un blocco di header (una riga di stato
    HTTP o almeno due header noti)."""
    righe = []
    for riga in (testo or "").splitlines():
        m = _RIGA_HEADER.match(riga)
        if m and (m[1].lower() in HEADER_NOTI or m[1].lower().startswith("x-")):
            righe.append((m[1], m[2]))
    noti = sum(1 for n, _ in righe if n.lower() in HEADER_NOTI)
    if not righe or (noti < 2 and not _STATO_HTTP.search(testo or "")):
        return None
    return righe


def _cookie(valore: str) -> dict:
    parti = [p.strip() for p in valore.split(";")]
    nome = parti[0].split("=", 1)[0].strip() if parti and "=" in parti[0] else (parti[0] if parti else "")
    attributi = {p.split("=", 1)[0].strip().lower(): (p.split("=", 1)[1].strip() if "=" in p else True) for p in parti[1:] if p}
    return {"nome": nome[:80], "httponly": "httponly" in attributi, "secure": "secure" in attributi,
            "samesite": str(attributi.get("samesite")) if "samesite" in attributi else None}


def analizza_header(righe: list[tuple[str, str]]) -> tuple[dict, list[dict], set]:
    """(riassunto, osservazioni, etichette). Ultimo valore vince, tranne Set-Cookie (tutti)."""
    valori, cookie = {}, []
    for nome, valore in righe:
        if nome.lower() == "set-cookie":
            cookie.append(_cookie(valore))
        else:
            valori[nome.lower()] = valore
    oss, tag, controlli = [], set(), []

    def manca(chiave, etichetta, titolo, severita, cwe, dettaglio, rimedio):
        controlli.append({"header": etichetta, "esito": "mancante"})
        tag.add(f"header_mancante:{chiave}")
        oss.append(_osservazione(f"header_{chiave}", titolo, severita, cwe, dettaglio, "header", rimedio))

    hsts = valori.get("strict-transport-security")
    if hsts is None:
        manca("hsts", "Strict-Transport-Security", "Manca Strict-Transport-Security", "media", "CWE-319",
              "Il browser non è obbligato a usare HTTPS (vale se il sito è servito in HTTPS).", RIMEDIO_HSTS)
    else:
        m = re.search(r"max-age\s*=\s*(\d+)", hsts, re.I)
        debole = not m or int(m[1]) < 15552000
        controlli.append({"header": "Strict-Transport-Security", "esito": "debole" if debole else "presente", "valore": hsts[:200]})
        if debole:
            oss.append(_osservazione("header_hsts_breve", "Strict-Transport-Security con max-age basso o assente",
                                     "bassa", "CWE-319", f"Valore: {hsts[:120]}.", "header", RIMEDIO_HSTS))
    csp = valori.get("content-security-policy")
    if csp is None:
        manca("csp", "Content-Security-Policy", "Manca Content-Security-Policy", "media", "CWE-693",
              "Nessuna politica che limiti script e contenuti caricati: un'iniezione di script ha più margine.",
              "Definire una Content-Security-Policy restrittiva (per esempio default-src 'self').")
    else:
        debole = bool(re.search(r"'unsafe-(inline|eval)'", csp))
        controlli.append({"header": "Content-Security-Policy", "esito": "debole" if debole else "presente", "valore": csp[:200]})
        if debole:
            oss.append(_osservazione("header_csp_debole", "Content-Security-Policy con 'unsafe-inline' o 'unsafe-eval'",
                                     "bassa", "CWE-693", "La politica permette script in linea o eval.", "header",
                                     "Togliere 'unsafe-inline' e 'unsafe-eval', usando nonce o hash per gli script necessari."))
    xcto = valori.get("x-content-type-options")
    if (xcto or "").strip().lower() != "nosniff":
        manca("xcto", "X-Content-Type-Options", "X-Content-Type-Options assente o diverso da nosniff", "bassa", "CWE-693",
              "Il browser può interpretare un file con un tipo diverso da quello dichiarato.",
              "Inviare X-Content-Type-Options: nosniff.")
    else:
        controlli.append({"header": "X-Content-Type-Options", "esito": "presente", "valore": xcto})
    xfo = valori.get("x-frame-options")
    if xfo is None and not re.search(r"frame-ancestors", csp or "", re.I):
        manca("xfo", "X-Frame-Options", "Né X-Frame-Options né frame-ancestors nella CSP", "media", "CWE-1021",
              "La pagina potrebbe essere incorporata da un altro sito (clickjacking).",
              "Inviare X-Frame-Options: DENY, o frame-ancestors 'none' nella Content-Security-Policy.")
    else:
        controlli.append({"header": "X-Frame-Options", "esito": "presente", "valore": (xfo or "frame-ancestors nella CSP")[:200]})
    rp = valori.get("referrer-policy")
    if rp is None:
        manca("referrer", "Referrer-Policy", "Manca Referrer-Policy", "bassa", "CWE-200",
              "L'indirizzo completo della pagina può finire ai siti esterni collegati.",
              "Inviare Referrer-Policy: strict-origin-when-cross-origin (o più restrittiva).")
    else:
        controlli.append({"header": "Referrer-Policy", "esito": "presente", "valore": rp[:200]})
    banner = []
    for chiave in ("server", "x-powered-by", "x-aspnet-version", "x-aspnetmvc-version", "x-generator"):
        if chiave in valori and (chiave != "server" or re.search(r"\d", valori[chiave])):
            banner.append({"header": chiave, "valore": valori[chiave][:120]})
    if banner:
        tag.add("banner_versione")
        oss.append(_osservazione("header_banner", "Header che dichiarano software e versioni", "bassa", "CWE-200",
                                 "; ".join(f"{b['header']}: {b['valore']}" for b in banner), "header",
                                 "Togliere o rendere generici questi header (per esempio server_tokens off, expose_php Off)."))
    acao = valori.get("access-control-allow-origin")
    if acao and acao.strip() == "*":
        tag.add("cors_aperto")
        cred = (valori.get("access-control-allow-credentials") or "").strip().lower() == "true"
        oss.append(_osservazione("header_cors", "CORS aperto a qualunque sito", "alta" if cred else "media", "CWE-942",
                                 "Access-Control-Allow-Origin: *" + (" con Allow-Credentials: true" if cred else ""), "header",
                                 "Ammettere solo le origini necessarie, mai «*» insieme alle credenziali."))
    for c in cookie:
        problemi = []
        sessione = bool(SESSIONE.search(c["nome"]))
        if not c["secure"]:
            problemi.append("senza Secure")
            oss.append(_osservazione(f"cookie_secure_{c['nome']}", f"Cookie «{c['nome']}» senza Secure",
                                     "media", "CWE-614", "Il cookie può viaggiare anche su HTTP in chiaro.", "header",
                                     "Aggiungere l'attributo Secure."))
        if not c["httponly"]:
            problemi.append("senza HttpOnly")
            oss.append(_osservazione(f"cookie_httponly_{c['nome']}", f"Cookie «{c['nome']}» senza HttpOnly",
                                     "media" if sessione else "bassa", "CWE-1004",
                                     "Uno script nella pagina può leggere il cookie.", "header",
                                     "Aggiungere l'attributo HttpOnly."))
        if c["samesite"] is None:
            problemi.append("senza SameSite")
            oss.append(_osservazione(f"cookie_samesite_{c['nome']}", f"Cookie «{c['nome']}» senza SameSite",
                                     "bassa", "CWE-1275", "Il cookie parte anche nelle richieste da altri siti.", "header",
                                     "Aggiungere SameSite=Lax o SameSite=Strict."))
        elif c["samesite"].lower() == "none" and not c["secure"]:
            problemi.append("SameSite=None senza Secure")
        c["problemi"] = problemi
        if problemi:
            tag.add("cookie_insicuro")
    riassunto = {"controlli": controlli, "cookie": cookie, "banner": banner,
                 "presenti": sorted(k for k in valori if k in HEADER_NOTI)}
    return riassunto, oss, tag


# ---------- endpoint, url, tecnologie ----------

def _etichette_percorso(percorso: str) -> set:
    tag = set()
    p = percorso.lower()
    segmenti = [s for s in p.split("?")[0].split("/") if s]
    if any(s.isdigit() or re.fullmatch(r"\{[^}]*id[^}]*\}|:\w*id\w*|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", s)
           for s in segmenti):
        tag.add("id_nel_percorso")
    if re.search(r"(^|/)(admin|administrator|manage|management|dashboard|wp-admin|backoffice|console)(/|$)", p):
        tag.add("admin")
    if re.search(r"(login|signin|sign-in|logon|auth|oauth|token|session)", p):
        tag.add("login")
    if re.search(r"(^|/)v\d+(/|$)|/(beta|internal|legacy)(/|$)", p):
        tag.add("versione_api")
    if _PARAMETRI_URL.search(p):
        tag.add("parametro_url")
    return tag


def estrai(testo: str) -> dict:
    """Tutti i fatti certi del testo, con le osservazioni e le etichette per la checklist."""
    t = testo or ""
    fatti = {"porte": [], "header": None, "endpoint": [], "url": [], "host": [], "indirizzi": [], "tecnologie": [],
             "osservazioni": [], "tag": [], "autorizzazione_citata": bool(_AUTORIZZAZIONE.search(t))}
    tag, oss = set(), []
    # nmap
    if NMAP.e_output_nmap(t):
        for p in NMAP.leggi(t):
            v = NMAP.valuta_porta(p)
            voce = {k: p[k] for k in ("host", "porta", "protocollo", "stato", "servizio", "versione")}
            voce |= {"sensibile": v["sensibile"], "nota": v["motivo"] if v["sensibile"] else ""}
            fatti["porte"].append(voce)
            if not p["stato"].startswith("open"):
                continue
            tag |= {"porte_aperte", f"porta:{p['porta']}"}
            servizio = NMAP.nome_servizio(p)
            if servizio or NMAP.chiave_sensibile(p):
                tag.add(f"servizio:{NMAP.chiave_sensibile(p) or servizio}")
            if p["versione"]:
                tag.add("versione")
            if v["sensibile"]:
                tag.add("servizio_sensibile")
                dove = f"{p['host']} {p['porta']}/{p['protocollo']}".strip()
                oss.append(_osservazione(f"porta_{p['host']}_{p['porta']}_{p['protocollo']}", f"{v['nome']} esposto ({dove})",
                                         v["severita"], v["cwe"], f"Porta aperta: {v['motivo']}.", "nmap", v["rimedio"]))
    # header
    righe = leggi_header(t)
    if righe:
        riassunto, oss_h, tag_h = analizza_header(righe)
        fatti["header"] = riassunto
        oss += oss_h
        tag |= tag_h
    # endpoint, url, indirizzi
    visti = set()
    for m in _METODO.finditer(t):
        percorso = urlsplit(m[2]).path or "/" if m[2].startswith("http") else m[2]
        chiave = (m[1], maschera_credenziali(percorso))
        if chiave not in visti and len(fatti["endpoint"]) < MAX_ENDPOINT:
            visti.add(chiave)
            fatti["endpoint"].append({"metodo": m[1], "percorso": chiave[1][:200]})
            tag |= {"endpoint", f"metodo:{m[1].lower()}"} | _etichette_percorso(m[2])
    for u in dict.fromkeys(_URL.findall(t)):
        u = u.rstrip(".,;:")
        if (urlsplit(u).hostname or "") in HOST_DEGLI_STRUMENTI:
            continue                     # «Starting Nmap ( https://nmap.org )» non è un bersaglio
        fatti["url"].append(maschera_credenziali(u)[:300])
        parti = urlsplit(u)
        if parti.hostname and parti.hostname not in fatti["host"]:
            fatti["host"].append(parti.hostname)
        if parti.path and parti.path != "/":
            tag |= {"endpoint"} | _etichette_percorso(parti.path + ("?" + parti.query if parti.query else ""))
    percorsi_metodo = {e["percorso"] for e in fatti["endpoint"]}
    testo_senza_url = _URL.sub(" ", t)
    for m in _PERCORSO.finditer(testo_senza_url):
        p = m[1].rstrip(".,;:")
        if len(p) < 2 or not re.search(r"[A-Za-z]", p) or p in percorsi_metodo or ("", p) in visti:
            continue
        if len(fatti["endpoint"]) >= MAX_ENDPOINT:
            break
        visti.add(("", p))
        fatti["endpoint"].append({"metodo": "", "percorso": p[:200]})
        tag |= {"endpoint"} | _etichette_percorso(p)
    fatti["indirizzi"] = list(dict.fromkeys(_IP.findall(t)))[:100]
    if fatti["indirizzi"]:
        tag.add("indirizzi")
    basso = t.lower()
    for chiave, nome in _TECNOLOGIE.items():
        if re.search(rf"(?<![\w.]){re.escape(chiave)}(?![\w])", basso):
            fatti["tecnologie"].append(nome)
            tag.add(f"tecnologia:{chiave.replace('.', '')}")
    fatti["osservazioni"] = sorted(oss, key=lambda o: (ORDINE_SEVERITA[o["severita"]], o["id"]))
    fatti["tag"] = sorted(tag)
    return fatti


_COOKIE_RIGA = re.compile(r"^(\s*(?:set-)?cookie:[ \t]*)(.*)$", re.I | re.M)
_CREDENZIALE_RIGA = re.compile(r"^(\s*(?:authorization|proxy-authorization|x-api-key|api-key|x-auth-token|x-csrf-token)"
                               r":[ \t]*)(?:(bearer|basic|digest|token)\s+)?\S.*$", re.I | re.M)
_URL_CREDENZIALI = re.compile(r"\b([a-z][a-z0-9+.-]*://[^:\s/@]+:)([^@\s/]+)@", re.I)
_QUERY_CREDENZIALI = re.compile(
    r"([?&](?:token|access_token|api[_-]?key|apikey|password|passwd|pwd|secret|auth|session[_-]?id|sid)=)[^&#\s\"']+",
    re.I,
)
NASCOSTO = "[nascosto]"


def _maschera_cookie(m) -> str:
    parti = []
    for i, p in enumerate(m[2].split(";")):
        nome, uguale, _ = p.partition("=")
        set_cookie = m[1].lower().lstrip().startswith("set-")
        # in Set-Cookie solo la prima coppia è nome=valore; in Cookie lo sono tutte
        parti.append(f"{nome}={NASCOSTO}" if uguale and (i == 0 or not set_cookie) else p)
    return m[1] + ";".join(parti)


def maschera_credenziali(testo: str) -> str:
    """Toglie dal testo i valori di cookie, credenziali negli header (Set-Cookie, Cookie,
    Authorization, chiavi API), password in URL e parametri query sensibili prima che arrivi al
    modello o ai file. Nomi e attributi (Secure, HttpOnly, SameSite) restano."""
    t = _COOKIE_RIGA.sub(_maschera_cookie, testo or "")
    t = _CREDENZIALE_RIGA.sub(lambda m: m[1] + (m[2] + " " if m[2] else "") + NASCOSTO, t)
    t = _URL_CREDENZIALI.sub(r"\1" + NASCOSTO + "@", t)
    return _QUERY_CREDENZIALI.sub(r"\1" + NASCOSTO, t)


def cookie_unici(cookie: list[dict]) -> list[dict]:
    """Un cookie per coppia (nome, problemi), nell'ordine in cui compaiono: lo stesso Set-Cookie
    ripetuto in cento risposte incollate è un fatto solo."""
    visti, out = set(), []
    for c in cookie:
        chiave = (c["nome"], tuple(c.get("problemi") or ()))
        if chiave not in visti:
            visti.add(chiave)
            out.append(c)
    return out


def conta_fatti(fatti: dict) -> int:
    return (len([p for p in fatti["porte"] if p["stato"].startswith("open")]) + len(fatti["endpoint"]) +
            len(fatti["indirizzi"]) + len(fatti["tecnologie"]) + (len(fatti["header"]["controlli"]) if fatti["header"] else 0))
