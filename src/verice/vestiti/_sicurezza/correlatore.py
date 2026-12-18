"""
Correlatore: dai fatti del grafo alle catene di rischio, e il materiale chiuso per il modello.

Tutto deterministico, senza modello. Tre tipi di catena:
- **esposizione**: un servizio raggiungibile legato a una dipendenza con una CVE o a un problema grave
  nel codice. Ogni passo dice da che cosa viene il legame: `stesso_prodotto` (nmap e la dipendenza
  nominano lo stesso software), `porta_nel_codice` (la porta è scritta nella riga segnalata),
  `importazione` (il file importa quella dipendenza), oppure `stesso_materiale`: le due cose sono
  state analizzate insieme e niente prova che siano collegate. Se c'è anche un solo passo di
  quest'ultimo tipo la catena è una «ipotesi», e lo dice;
- **cluster**: un file con problemi gravi di famiglie diverse (per esempio input non validato e un
  segreto nel codice);
- **conferma**: problemi trovati nello stesso punto da almeno due motori.

`esporta_digest_per_llm` riduce il grafo a poche migliaia di caratteri con l'elenco chiuso degli id;
`verifica_sintesi_contro_grafo` segnala ogni id, CVE, porta o file citato dal modello che lì non c'è.
"""
import re
from collections import defaultdict

from ...utilita_verifica import ORDINE_SEVERITA
from .adattatori_motori import normale
from .grafo_fatti import GrafoFatti

GRAVI = ("critica", "alta")
MAX_CATENE = 12
MAX_PER_PASSO = 3
MAX_MEMBRI = 6
MAX_ARCHI_CWE = 20
PORTE_WEB = frozenset({80, 443, 3000, 5000, 8000, 8080, 8443, 8888})
_TIPI = ("esposizione", "superficie_web", "cluster", "conferma")

FAMIGLIE = {"CWE-78": "input", "CWE-89": "input", "CWE-95": "input", "CWE-79": "input", "CWE-22": "input", "CWE-502": "input",
            "CWE-918": "input", "CWE-611": "input", "CWE-798": "segreti", "CWE-312": "segreti", "CWE-295": "accesso",
            "CWE-306": "accesso", "CWE-287": "accesso", "CWE-862": "accesso", "CWE-319": "accesso", "CWE-327": "crittografia",
            "CWE-489": "configurazione", "CWE-250": "configurazione", "CWE-942": "configurazione", "CWE-1327": "configurazione",
            "CWE-494": "fornitura"}
NOMI_FAMIGLIE = {"input": "input non validato", "segreti": "segreti nel codice", "accesso": "autenticazione o canale debole",
                 "crittografia": "crittografia debole", "configurazione": "configurazione insicura",
                 "fornitura": "componenti non verificati"}


def _peggiore(fatti: list[dict]) -> str:
    return min((f["severita"] for f in fatti), key=ORDINE_SEVERITA.__getitem__)


def _dove(f: dict) -> str:
    """Dove sta il fatto, in breve: «file:riga», «flask@0.12», «host:5000/tcp»."""
    return f"{f['asset']}:{f['riga']}" if f["asset_tipo"] == "file" and f["riga"] else f["asset"]


# ---------- catene ----------

# Una porta scritta in una riga di codice o di configurazione: port=5000, EXPOSE 5000, listen 80, host:8080.
_PORTA_IN_RIGA = re.compile(r"(?i)(?:\bport\w*[\"']?\s*[=:,]\s*|\bEXPOSE\s+|\blisten\s+|[\w.\"']:)(\d{2,5})\b")

# Ecosistemi e manifest di librerie applicative (non pacchetti OS/demoni server).
_ECOSISTEMI_LIBRERIA = frozenset({
    "pip", "pypi", "poetry", "pipenv", "conda",
    "npm", "yarn", "pnpm", "node-pkg",
    "cargo", "gomod", "gobinary",
    "maven", "pom", "gradle", "jar",
    "bundler", "gemspec", "composer",
    "nuget", "dotnet", "pub", "hex", "cocoapods", "swift", "conan",
})
_MANIFEST_LIBRERIA = re.compile(
    r"(?i)(?:^|/)(?:requirements[^/]*\.txt|pyproject\.toml|poetry\.lock|pipfile(?:\.lock)?|"
    r"setup\.(?:py|cfg)|package(?:-lock)?\.json|yarn\.lock|pnpm-lock\.yaml|"
    r"go\.(?:mod|sum)|cargo\.(?:toml|lock)|pom\.xml|build\.gradle(?:\.kts)?|"
    r"gemfile(?:\.lock)?|composer\.(?:json|lock)|packages\.config|[^/]+\.csproj)$"
)
# Pacchetti libreria che implementano essi stessi il server applicativo esposto (es. Werkzeug httpd).
_SERVER_IN_LIBRERIA = frozenset({
    "werkzeug", "gunicorn", "uvicorn", "waitress", "hypercorn", "tornado",
    "flask", "django", "fastapi", "starlette", "bottle", "cherrypy", "twisted",
    "express", "koa", "fastify", "hapi",
    "jetty", "tomcat", "undertow", "netty",
    "puma", "unicorn", "thin", "webrick",
    "kestrel", "actix", "rocket", "axum", "warp",
})
_LEGAMI_IPOTESI = frozenset({"stesso_materiale", "libreria_client"})


def _e_dipendenza_libreria(d: dict, meta_d: dict) -> tuple[bool, str]:
    """Vero se la dipendenza appartiene a un ecosistema di libreria applicativa (es. pip/npm/cargo/gomod/maven
    o manifest `requirements.txt`, `package.json`, ecc.) anziché a un pacchetto OS/demone server."""
    classe = str(meta_d.get("classe_pacchetto") or "").strip().lower()
    eco = str(meta_d.get("ecosistema") or "").strip().lower()
    if classe == "lang-pkgs" or eco in _ECOSISTEMI_LIBRERIA:
        return True, eco or classe
    sorgenti = [str(meta_d.get("manifest") or "")] + [
        str(r.get("sorgente") or "") for r in (d.get("ricevute") or ())
    ]
    for s in sorgenti:
        if s and _MANIFEST_LIBRERIA.search(s.replace("\\", "/")):
            return True, s.rsplit("/", 1)[-1]
    return False, ""


def _esposizioni(grafo: GrafoFatti, sid: int, fatti: list[dict]) -> tuple[list[dict], set]:
    """(catene, archi fra asset): una catena per ogni servizio con un legame osservato, e una sola
    «ipotesi» che riunisce gli altri servizi web."""
    meta = {a["pk"]: a["metadati"] for a in grafo.asset(sid)}
    esposti = [f for f in fatti if f["asset_tipo"] in ("porta", "servizio", "endpoint")]
    dipendenze = [f for f in fatti if f["asset_tipo"] == "dipendenza" and f["cve"] and f["severita"] in GRAVI]
    codice = [f for f in fatti if f["asset_tipo"] == "file" and f["severita"] in GRAVI]
    # Indici, calcolati una volta: con migliaia di problemi e centinaia di porte i confronti a coppie pesano.
    nomi = {d["asset_pk"]: str(meta[d["asset_pk"]].get("pacchetto") or "") for d in dipendenze}
    moduli = {pk: normale(n) for pk, n in nomi.items()}
    importa = {pk: {normale(m): riga for m, riga in (meta[pk].get("importa") or {}).items()} for pk in {f["asset_pk"] for f in codice}}
    dip_per_modulo, codice_per_modulo, codice_per_porta = defaultdict(list), defaultdict(list), defaultdict(list)
    for d in dipendenze:
        dip_per_modulo[moduli[d["asset_pk"]]].append(d)
    for c in codice:
        for m in importa[c["asset_pk"]]:
            if m in dip_per_modulo:
                codice_per_modulo[m].append(c)
        for p in {int(p) for r in c["ricevute"] for p in _PORTA_IN_RIGA.findall(r["estratto"])}:
            codice_per_porta[p].append(c)

    def pacchetto(d):
        return nomi[d["asset_pk"]]

    def passo(da, a, legame, motivo):
        return {"da": da["id"], "a": a["id"], "legame": legame, "motivo": motivo}

    def import_di(c, d):
        return importa[c["asset_pk"]].get(moduli[d["asset_pk"]])

    def passo_import(da, a, c, d):
        return passo(da, a, "importazione", f"{c['asset']} importa {pacchetto(d)} alla riga {import_di(c, d)}")

    catene, archi, senza_legame = [], set(), []
    for e in esposti:
        m = meta[e["asset_pk"]]
        parole = set(re.findall(r"[a-z0-9]+(?:[._-][a-z]+)*", f"{m.get('servizio', '')} {m.get('versione', '')}".lower()))
        parole = {normale(p) for p in parole}
        dirette = [d for p in sorted(parole) if len(p) > 2 for d in dip_per_modulo.get(p, ())][:MAX_PER_PASSO]
        porta = m.get("porta")
        nel_codice = codice_per_porta.get(porta, [])[:MAX_PER_PASSO]
        passi, membri = [], [e]
        for d in dirette:
            e_lib, eco = _e_dipendenza_libreria(d, meta[d["asset_pk"]])
            mod_d = moduli[d["asset_pk"]]
            if e_lib and mod_d not in _SERVER_IN_LIBRERIA:
                passi.append(passo(
                    e,
                    d,
                    "libreria_client",
                    f"possibile omonimia: il servizio esposto è «{m.get('servizio')} {m.get('versione')}», "
                    f"mentre {d['asset']} è una libreria applicativa/client ({eco}) e non il demone server",
                ))
            else:
                passi.append(passo(
                    e,
                    d,
                    "stesso_prodotto",
                    f"il servizio si presenta come «{m.get('servizio')} {m.get('versione')}» e fra le "
                    f"dipendenze c'è {d['asset']}",
                ))
            membri.append(d)
        for c in nel_codice:
            passi.append(passo(e, c, "porta_nel_codice", f"la porta {porta} è scritta in {_dove(c)}"))
            membri.append(c)
        # secondo salto: dal codice alle dipendenze che importa, e viceversa; poi gli altri problemi del file
        for c in nel_codice:
            for d in [d for mod in importa[c["asset_pk"]] for d in dip_per_modulo.get(mod, ()) if d not in membri][:MAX_PER_PASSO]:
                passi.append(passo_import(c, d, c, d))
                membri.append(d)
        for d in dirette:
            for c in [c for c in codice_per_modulo[moduli[d["asset_pk"]]] if c not in membri][:MAX_PER_PASSO]:
                passi.append(passo_import(d, c, c, d))
                membri.append(c)
        if passi:
            catene.append(_catena_esposizione([e], membri, passi))
            archi |= {(e["asset_pk"], x["asset_pk"]) for x in membri[1:]}
        elif m.get("web") or porta in PORTE_WEB:
            senza_legame.append(e)
    if senza_legame and (dipendenze or codice):
        primi = senza_legame[:MAX_PER_PASSO]
        legate = next(((c, d) for d in dipendenze for c in codice_per_modulo[moduli[d["asset_pk"]]]), None)
        c, d = legate or (codice[0] if codice else None, dipendenze[0] if dipendenze else None)
        passi, membri = [], list(primi)
        primo = d or c
        for e in primi:
            passi.append(passo(e, primo, "stesso_materiale", "analizzati insieme: verifica se il servizio usa davvero questo codice"))
            archi.add((e["asset_pk"], primo["asset_pk"]))
        membri.append(primo)
        if d and c:
            passi.append(passo_import(d, c, c, d) if legate else
                         passo(d, c, "stesso_materiale", "analizzati insieme: nessun import trovato fra i due"))
            membri.append(c)
        catene.append(_catena_esposizione(primi, membri, passi))
    return catene, archi


def _catena_esposizione(esposti: list[dict], membri: list[dict], passi: list[dict]) -> dict:
    membri = membri[:len(esposti) + MAX_MEMBRI]
    ids = {m["id"] for m in membri}
    passi = [p for p in passi if p["da"] in ids and p["a"] in ids]
    certa = bool(passi) and all(p["legame"] not in _LEGAMI_IPOTESI for p in passi)
    cve = [m for m in membri if m["cve"]]
    codice = [m for m in membri if m["asset_tipo"] == "file"]
    parti = ([f"{len(cve)} dipendenze vulnerabili" if len(cve) > 1 else "una dipendenza vulnerabile"] if cve else []) + \
        ([f"{len(codice)} problemi gravi nel codice" if len(codice) > 1 else "un problema grave nel codice"] if codice else [])
    servizio = esposti[0]["asset"] + (f" e altri {len(esposti) - 1}" if len(esposti) > 1 else "")
    return {"tipo": "esposizione", "severita": _peggiore(membri), "certezza": "verificabile" if certa else "ipotesi",
            "titolo": f"Servizio raggiungibile ({servizio}) " + ("collegato a " if certa else "forse collegato a ") + " e ".join(parti),
            "passi": passi, "membri": membri}


def _cluster(fatti: list[dict]) -> list[dict]:
    per_file = defaultdict(list)
    for f in fatti:
        if f["asset_tipo"] == "file" and f["severita"] in GRAVI and f["classe"] in FAMIGLIE:
            per_file[f["asset"]].append(f)
    out = []
    for file, suoi in per_file.items():
        famiglie = list(dict.fromkeys(FAMIGLIE[f["classe"]] for f in suoi))
        if len(famiglie) < 2:
            continue
        # uno per classe di debolezza, alternando le famiglie: un file con cinque iniezioni non nasconde il segreto
        per_classe = list({f["classe"]: f for f in reversed(suoi)}.values())
        per_classe.sort(key=lambda f: (sum(FAMIGLIE[g["classe"]] == FAMIGLIE[f["classe"]] and suoi.index(g) < suoi.index(f)
                                           for g in per_classe), suoi.index(f)))
        membri = sorted(per_classe[:MAX_MEMBRI], key=suoi.index)
        out.append({"tipo": "cluster", "severita": _peggiore(membri), "certezza": "verificabile", "passi": [], "membri": membri,
                    "titolo": f"{file}: {len(suoi)} problemi gravi di {len(famiglie)} tipi diversi ("
                              + ", ".join(NOMI_FAMIGLIE[x] for x in famiglie) + ")"})
    return out


def _conferme(fatti: list[dict]) -> list[dict]:
    per_asset = defaultdict(list)
    for f in fatti:
        if f["multi_motore"]:
            per_asset[f["asset"]].append(f)
    out = []
    for nome, suoi in per_asset.items():
        motori = sorted({m for f in suoi for m in f["motori"]})
        out.append({"tipo": "conferma", "severita": _peggiore(suoi), "certezza": "verificabile", "passi": [],
                    "membri": suoi[:MAX_MEMBRI],
                    "titolo": f"{nome}: {len(suoi)} " + ("problema confermato" if len(suoi) == 1 else "problemi confermati")
                              + " da più motori (" + ", ".join(motori) + ")"})
    return out


def _collega_import(grafo: GrafoFatti, sid: int) -> None:
    """Arco file → dipendenza per ogni import che corrisponde a un pacchetto del grafo."""
    asset = grafo.asset(sid)
    pacchetti = defaultdict(list)
    for a in asset:
        if a["tipo"] == "dipendenza":
            pacchetti[normale(str(a["metadati"].get("pacchetto") or ""))].append(a["pk"])
    for a in asset:
        for modulo in a["metadati"].get("importa") or {}:
            for pk in pacchetti.get(normale(modulo), ()):
                grafo.collega(sid, a["pk"], pk, "usa_dipendenza")


def _superficie_web(grafo: GrafoFatti, sid: int, fatti: list[dict]) -> tuple[list[dict], set]:
    """Collega in una catena deterministica porta/servizio HTTP(S) esposto + header mancanti/deboli
    + cookie non protetti (tipico scenario di pentest web/rete)."""
    meta = {a["pk"]: a["metadati"] for a in grafo.asset(sid)}
    porte_web = [
        f for f in fatti
        if f["asset_tipo"] in ("porta", "servizio")
        and (meta.get(f["asset_pk"], {}).get("web") or meta.get(f["asset_pk"], {}).get("porta") in PORTE_WEB)
    ]
    header_f = [
        f for f in fatti
        if f["motore"] in ("http", "pentester")
        and (str(f["regola_id"]).startswith(("http_", "header_"))
             or f["classe"] in ("CWE-319", "CWE-693", "CWE-1021", "CWE-942"))
        and "cookie" not in str(f["regola_id"])
    ]
    cookie_f = [
        f for f in fatti
        if "cookie" in str(f["regola_id"]) or f["classe"] in ("CWE-614", "CWE-1004", "CWE-1275")
    ]
    presenti = sum(bool(x) for x in (porte_web, header_f, cookie_f))
    if presenti < 2 or not (header_f or cookie_f):
        return [], set()

    def _host_di(f: dict) -> str:
        m = meta.get(f["asset_pk"], {})
        h = str(m.get("host") or "").strip().lower()
        if h:
            return h
        chiave = str(f.get("asset") or "")
        if ":" in chiave and f["asset_tipo"] == "porta":
            return chiave.rsplit(":", 1)[0].strip().lower()
        return chiave.strip().lower()

    membri: list[dict] = []
    passi: list[dict] = []
    archi: set[tuple[int, int]] = set()

    porta0 = porte_web[0] if porte_web else None
    hdrs = header_f[:2]
    cks = cookie_f[:2]

    host_p = _host_di(porta0) if porta0 else ""
    host_hc = {_host_di(x) for x in (*hdrs, *cks) if _host_di(x) not in ("", "http")}
    stesso_host = (not host_p) or (not host_hc) or (host_p in host_hc)
    legame = "stesso_host" if stesso_host else "stesso_materiale"

    if porta0:
        membri.append(porta0)
        for h in hdrs:
            membri.append(h)
            passi.append({"da": porta0["id"], "a": h["id"], "legame": legame,
                          "motivo": f"servizio web {porta0['asset']} con {h['titolo'].lower()}"})
            archi.add((porta0["asset_pk"], h["asset_pk"]))
        for c in cks:
            membri.append(c)
            da = hdrs[0] if hdrs else porta0
            passi.append({"da": da["id"], "a": c["id"], "legame": legame,
                          "motivo": f"cookie di sessione/applicativo non protetto ({c['titolo']})"})
            archi.add((da["asset_pk"], c["asset_pk"]))
    else:
        membri.extend(hdrs)
        for c in cks:
            membri.append(c)
            passi.append({"da": hdrs[0]["id"], "a": c["id"], "legame": "stesso_host",
                          "motivo": f"header di sicurezza assenti insieme a {c['titolo'].lower()}"})
            archi.add((hdrs[0]["asset_pk"], c["asset_pk"]))

    # Deduplica mantenendo l'ordine
    membri_unici: list[dict] = []
    visti: set[str] = set()
    for m in membri:
        if m["id"] not in visti:
            visti.add(m["id"])
            membri_unici.append(m)
    membri_unici = membri_unici[:MAX_MEMBRI]
    ids_ok = {m["id"] for m in membri_unici}
    passi = [p for p in passi if p["da"] in ids_ok and p["a"] in ids_ok]
    if len(membri_unici) < 2 or not passi:
        return [], set()

    certa = all(p["legame"] != "stesso_materiale" for p in passi)
    parti_tit = []
    if porta0:
        parti_tit.append(f"servizio esposto ({porta0['asset']})")
    if hdrs:
        parti_tit.append("header di sicurezza mancanti/deboli")
    if cks:
        parti_tit.append("cookie non protetti")
    catena = {
        "tipo": "superficie_web",
        "severita": _peggiore(membri_unici),
        "certezza": "verificabile" if certa else "ipotesi",
        "titolo": "Superficie web indebolita: " + " + ".join(parti_tit),
        "passi": passi,
        "membri": membri_unici,
    }
    return [catena], archi


def correla(grafo: GrafoFatti, sid: int) -> list[dict]:
    """Calcola archi e catene della scansione, li scrive nel grafo e restituisce le catene (C1, C2…)."""
    _collega_import(grafo, sid)
    fatti = [f for f in grafo.fatti(sid, origini=("osservato",)) if f["id"]]
    esposizioni, archi = _esposizioni(grafo, sid, fatti)
    web_catene, archi_web = _superficie_web(grafo, sid, fatti)
    archi |= archi_web
    catene = esposizioni + web_catene + _cluster(fatti) + _conferme(fatti)
    catene.sort(key=lambda c: (ORDINE_SEVERITA[c["severita"]], c["certezza"] != "verificabile", _TIPI.index(c["tipo"]),
                               [int(m["id"][1:]) for m in c["membri"]]))
    for da, a in sorted(archi):
        grafo.collega(sid, da, a, "amplifica_rischio")
    # A stella dal primo file: le coppie sarebbero quadratiche.
    per_classe = defaultdict(dict)
    for f in fatti:
        if f["asset_tipo"] == "file" and f["severita"] in GRAVI:
            per_classe[f["classe"]].setdefault(f["asset_pk"])
    for _, insieme in sorted(per_classe.items()):
        pks = list(insieme)
        for pk in pks[1:MAX_ARCHI_CWE + 1]:
            grafo.collega(sid, pks[0], pk, "condivide_cwe")
    grafo.aggiungi_catene(sid, [{**c, "fatti": [m["pk"] for m in c["membri"]]} for c in catene[:MAX_CATENE]])
    return grafo.catene(sid)


# ---------- digest per il modello ----------

MAX_FATTI_DIGEST = 24
MAX_CATENE_DIGEST = 6
# Circa 2000 token: su un PC senza scheda grafica la lettura del prompt è la parte lenta.
MAX_CARATTERI_DIGEST = 7000
MAX_PROVA = 120
_CVE = re.compile(r"\b(?:CVE-\d{4}-\d{4,}|GHSA(?:-[0-9a-z]{4}){3})\b", re.I)


def esporta_digest_per_llm(grafo: GrafoFatti, sid: int, *, max_fatti: int = MAX_FATTI_DIGEST,
                           max_caratteri: int = MAX_CARATTERI_DIGEST) -> dict:
    """Il grafo in breve: solo fatti osservati e catene calcolate, con gli id ammessi. Entrano prima i
    fatti delle catene, poi i più gravi; quello che non ci sta si conta in `omessi`."""
    tutti = [f for f in grafo.fatti(sid, origini=("osservato",)) if f["id"]]
    catene = grafo.catene(sid)
    per_id = {f["id"]: f for f in tutti}
    nelle_catene = list(dict.fromkeys(i for c in catene[:MAX_CATENE_DIGEST] for i in c["fatti"]))
    scelti = (nelle_catene + [f["id"] for f in tutti if f["id"] not in set(nelle_catene)])[:max_fatti]
    while True:
        dentro = set(scelti)
        mostrati = sorted((per_id[i] for i in scelti), key=lambda f: int(f["id"][1:]))
        ammesse = [c for c in catene[:MAX_CATENE_DIGEST] if set(c["fatti"]) <= dentro]
        digest = {
            "fatti": [{"id": f["id"], "origine": f["origine"], "severita": f["severita"], "cwe": f["cwe"], "cve": f["cve"],
                       "titolo": f["titolo"][:MAX_PROVA], "dove": _dove(f), "motori": f["motori"], "multi_motore": f["multi_motore"],
                       "ricevute": [{"sorgente": r["sorgente"], "riga": r["riga_inizio"],
                                     "estratto": " ".join(r["estratto"].split())[:MAX_PROVA]} for r in f["ricevute"][:2]]}
                      for f in mostrati],
            "catene": [{k: c[k] for k in ("id", "origine", "tipo", "severita", "certezza", "titolo", "fatti", "passi")} for c in ammesse],
            "id_fatti_validi": [f["id"] for f in mostrati], "id_catene_validi": [c["id"] for c in ammesse],
            "asset_validi": sorted({f["asset"] for f in mostrati} | {r["sorgente"] for f in mostrati for r in f["ricevute"]}),
            "cve_validi": sorted({f["cve"] for f in mostrati if f["cve"]}),
            "porte_valide": sorted({int(m[1]) for f in mostrati if f["asset_tipo"] == "porta"
                                    and (m := re.search(r":(\d+)/\w+$", f["asset"]))}),
            "omessi": {"fatti": len(tutti) - len(mostrati), "catene": len(catene) - len(ammesse)}}
        if len(testo_digest(digest)) <= max_caratteri or not scelti:
            return digest
        scelti = scelti[:-1]


def testo_digest(digest: dict) -> str:
    """Il digest come lo legge il modello: una riga per fatto e per catena, meno token del JSON."""
    righe = ["FATTI (id | gravità | debolezza | dove | problema | prova | motori)"]
    for f in digest["fatti"]:
        prova = next((r["estratto"] for r in f["ricevute"] if r["estratto"]), "")
        righe.append(" | ".join((f["id"], f["severita"], f["cve"] or f["cwe"] or "-", f["dove"], f["titolo"], prova or "-",
                                 "+".join(f["motori"]))))
    if digest["catene"]:
        righe += ["", "CATENE CALCOLATE (id | gravità | certezza | descrizione | fatti)"]
        for c in digest["catene"]:
            certezza = "verificabile" if c["certezza"] == "verificabile" else "ipotesi (non confermata, da verificare)"
            righe.append(" | ".join((c["id"], c["severita"], certezza, c["titolo"], " ".join(c["fatti"]))))
            righe += [f"  {p['da']} -> {p['a']}{' [ipotesi]' if p.get('legame') == 'stesso_materiale' else ''}: {p['motivo']}"
                      for p in c["passi"]]
    righe += ["", "ID AMMESSI: " + " ".join(digest["id_fatti_validi"] + digest["id_catene_validi"])]
    if digest["omessi"]["fatti"]:
        righe.append(f"(altri {digest['omessi']['fatti']} fatti meno gravi non sono mostrati)")
    return "\n".join(righe)


# ---------- verifica di quello che scrive il modello ----------

_ID_BREVE = re.compile(r"(?<![\w-])[FC]\d{1,5}(?:-[FC]\d{1,5})*(?![\w-])")
_PORTA_PROTOCOLLO = re.compile(r"\b(\d{1,5})/(?:tcp|udp|sctp)\b", re.I)
_PORTA_PAROLA = re.compile(r"\b(?:port[ae]?|ports)\s+(?:n\.?\s*)?(\d{1,5}(?:\s*(?:,|\be\b|\bed\b|\bo\b|\band\b)\s*\d{1,5})*)(?!\w|\.\d)", re.I)
_PORTA_INDIRIZZO = re.compile(r"(?:\b(?:\d{1,3}\.){3}\d{1,3}|\blocalhost|\[::1?\]):(\d{1,5})\b")
_PORTA_URL = re.compile(r"https?://[^\s:/]+:(\d{1,5})\b", re.I)
_PORTA_SCRITTA = re.compile(r"(?i)\b(?:port\w*[\"']?\s*[=:]\s*|EXPOSE\s+|listen\s+)(\d{1,5})\b")
_FILE = re.compile(r"(?<![\w/.@-])((?:[\w.@-]+/)*[\w@-][\w.@-]*\.(?:py|pyi|js|mjs|cjs|jsx|ts|tsx|java|go|rs|rb|php|cs|kt|swift|c|h|cpp|"
                   r"hpp|sh|bash|ps1|ya?ml|json|toml|ini|cfg|conf|env|txt|md|xml|sql|html?|tf|lock|properties|gradle))(?![\w/(-]|\.[A-Za-z_])"
                   r"|(?<![\w/.-])((?:[\w.@-]+/)*(?:Dockerfile|Containerfile|\.env)(?:\.\w+)?)(?![\w/])")
# Sembrano file ma sono nomi di tecnologie o attributi comuni nel codice.
_NON_FILE = frozenset({"node.js", "vue.js", "next.js", "nuxt.js", "express.js", "react.js", "three.js", "d3.js", "angular.js",
                       "request.json", "response.json", "req.json", "res.json", "resp.json", "r.json",
                       "process.env", "import.meta.env"})


def _stringhe(valore) -> list[str]:
    if isinstance(valore, str):
        return [valore]
    if isinstance(valore, dict):
        return [s for v in valore.values() for s in _stringhe(v)]
    if isinstance(valore, (list, tuple)):
        return [s for v in valore for s in _stringhe(v)]
    return []


def _estrai_id(testo: str) -> list[str]:
    senza_cve = _CVE.sub(" ", testo)
    return list(dict.fromkeys(p for gruppo in _ID_BREVE.findall(senza_cve) for p in gruppo.split("-")))


def _estrai_porte(testo: str) -> list[str]:
    porte = (_PORTA_PROTOCOLLO.findall(testo) + _PORTA_INDIRIZZO.findall(testo) +
             _PORTA_URL.findall(testo) + _PORTA_SCRITTA.findall(testo))
    porte += [n for gruppo in _PORTA_PAROLA.findall(testo) for n in re.findall(r"\d+", gruppo)]
    return porte


def verifica_sintesi_contro_grafo(testo_o_json, digest: dict, tipi=("id", "cve", "porta", "file")) -> dict:
    """Quello che il modello cita e che nel materiale che ha ricevuto non c'è:
    {"promossa", "motivo", "non_supportati": [{"tipo", "riferimento"}], "citati": [id validi]}.

    `promossa`: nessun riferimento inventato e almeno un id valido. Vale quello che il digest contiene:
    un id non mostrato al modello non può essere una citazione."""
    testo = "\n".join(_stringhe(testo_o_json))
    materiale = "\n".join(_stringhe(digest))
    ids = set(digest["id_fatti_validi"]) | set(digest["id_catene_validi"])
    citati = _estrai_id(testo)
    trovati: list[tuple[str, str]] = []
    if "id" in tipi:
        trovati += [("id", i) for i in citati if i not in ids]
    if "cve" in tipi:
        note = {c.upper() for c in _CVE.findall(materiale)}
        trovati += [("cve", c) for c in _CVE.findall(testo) if c.upper() not in note]
    if "porta" in tipi:
        note = set(digest["porte_valide"]) | {int(p) for p in _estrai_porte(materiale)}
        trovati += [("porta", p) for p in _estrai_porte(testo) if int(p) not in note]
    if "file" in tipi:
        noti = {a.lower() for a in digest["asset_validi"]}
        noti |= {f.lower() for m in _FILE.findall(materiale) for f in m if f}
        noti |= {n.rsplit("/", 1)[-1] for n in noti}
        for m in _FILE.findall(testo):
            f = (m[0] or m[1]).removeprefix("./")
            if f.lower() not in noti and f.lower() not in _NON_FILE:
                trovati.append(("file", f))
    non_supportati = [{"tipo": t, "riferimento": r} for t, r in dict.fromkeys(trovati)]
    validi = [i for i in citati if i in ids]
    motivo = "cita riferimenti che non hanno una ricevuta" if non_supportati else "" if validi else "non cita nessun fatto del grafo"
    return {"promossa": not motivo, "motivo": motivo, "non_supportati": non_supportati, "citati": validi}


SEGNO = " [non supportato da ricevuta]"


def _annota_porta(testo: str, porta: str) -> str:
    """Segna una porta inventata solo dove appare come porta (mai in CWE-80 o «riga 80»)."""
    p = re.escape(porta)
    pattern = re.compile(
        rf"(?i)"
        rf"(?P<proto>(?<![\w.-]){p}/(?:tcp|udp|sctp)(?!\w| \[non supp))"
        rf"|(?P<addr>(?:\b(?:\d{{1,3}}\.){{3}}\d{{1,3}}|\blocalhost|\[::1?\]|https?://[^\s:/]+):{p}(?!\w|\.\d| \[non supp))"
        rf"|(?P<scritta>\b(?:port\w*[\"']?\s*[=:]\s*|EXPOSE\s+|listen\s+){p}(?!\w|\.\d| \[non supp))"
        rf"|(?P<parola>\b(?:port[ae]?|ports)\s+(?:n\.?\s*)?(?:\d{{1,5}}\s*(?:,|\be\b|\bed\b|\bo\b|\band\b)\s*)*{p}(?!\w|\.\d| \[non supp))"
    )
    return pattern.sub(lambda m: m[0] + SEGNO, testo)


def annota(testo: str, verifica: dict) -> str:
    """Il testo del modello con un segno accanto a ogni riferimento non supportato."""
    testo = testo or ""
    for x in sorted(verifica["non_supportati"], key=lambda x: -len(x["riferimento"])):
        rif = x["riferimento"]
        if x["tipo"] == "porta":
            testo = _annota_porta(testo, rif)
        elif x["tipo"] == "id":
            testo = re.sub(
                rf"(?:(?<![\w.-])|(?<=\d-)){re.escape(rif)}(?:(?![\w-])|(?=-[FC]\d))(?! \[non supp)",
                lambda m: m[0] + SEGNO, testo)
        else:
            testo = re.sub(
                rf"(?<![\w/.-]){re.escape(rif)}(?![\w-])(?!\w| \[non supp)",
                lambda m: m[0] + SEGNO, testo)
    return testo
