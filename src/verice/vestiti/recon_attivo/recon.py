"""
Recon attivo: ciclo di ricognizione autonomo «AI-assisted».

A differenza degli altri vestiti di sicurezza, questo SI COLLEGA: lancia nmap (via
`_sicurezza/scansione_rete.py`, l'unico punto guardato) verso un bersaglio AUTORIZZATO.

Autonomo ma limitato per costruzione:
- un **pianificatore deterministico** (`candidati`) calcola, dallo stato dei fatti, le sole azioni
  sensate del menu chiuso (scopri host → porte comuni → dettaglio dei servizi sensibili);
- il modello **sceglie e ordina** fra quei candidati (`_scegli`, JSON vincolato); non inventa azioni,
  bersagli o flag. Se il modello non risponde o sbaglia, si prende il primo candidato (fail-safe):
  il ciclo funziona anche con un modello piccolo;
- limiti duri: `MAX_PASSI`, tetto di tempo d'orologio, nessuna azione ripetuta. Ogni nmap ha il suo
  timeout. La finestra del modello sale a gradini (`motori.finestra_a_gradini`): è il contesto che
  ad ARTEX non bastava.

Gate: senza un AMBITO e un'AUTORIZZAZIONE esplicita nel primo messaggio, non parte nessuna scansione.
La proposta di sfruttamento per ogni problema trovato è aggiunta nella Fase C.
"""
import json
import re
import time

from ...motori import chat_completa, estrai_json, finestra_a_gradini, stima_token_prudente
from ...strumenti import COME_INSTALLARE
from .._sicurezza import nmap as NMAP
from .._sicurezza import scansione_rete as SR
from ..pentester import evidenze as EV

MAX_PASSI = 16
MAX_SECONDI = 1200
MAX_TOKEN = 400                       # la scelta è un JSON minuscolo
TIMEOUT = 120
MAX_HOST_IN_PROMPT = 40               # host elencati al modello (come i tetti di pentester.py)

_RE_AMBITO = re.compile(r"^[ \t]*(?:AMBITO|BERSAGLIO|SCOPE|TARGET)[ \t]*:[ \t]*(.+?)[ \t]*$", re.I | re.M)
_RE_AUTORIZZATO = re.compile(r"^[ \t]*(?:AUTORIZZATO|AUTHORIZED)[ \t]*:[ \t]*(.+?)[ \t]*$", re.I | re.M)
_AFFERMATIVI = frozenset({
    "sì", "si", "yes", "y", "true", "autorizzo", "confermo", "ok",
    "ho l'autorizzazione", "autorizzata", "autorizzato",
})
_RE_REPORT_HOST = re.compile(r"^Nmap scan report for (?:.*\(([^)]+)\)|(\S+))", re.M)

ISTRUZIONE = (
    "Per avviare una ricognizione servono, nel messaggio, l'ambito autorizzato e la conferma esplicita "
    "di avere l'autorizzazione. Esempio:\n\n```\nAMBITO: 192.0.2.0/24\nAUTORIZZATO: sì\n```\n\n"
    "Usa questo vestito SOLO su sistemi tuoi o con un'autorizzazione scritta: nmap si collega davvero "
    "al bersaglio.")
NMAP_ASSENTE = (f"**nmap non è installato** e il recon attivo lo richiede: {COME_INSTALLARE} "
                "(o installalo da https://nmap.org). Gli altri vestiti di sicurezza funzionano senza nmap.")

PROMPT_SCELTA = """Sei l'orchestratore di una ricognizione di rete AUTORIZZATA. Dato l'ambito, i fatti già raccolti e un elenco NUMERATO di azioni possibili, scegli la prossima azione da eseguire e spiega in breve perché. Rispondi SOLO con un oggetto JSON {"scelta": <numero dell'elenco>, "motivo": "<una frase>"}. Non proporre azioni fuori dall'elenco: le uniche azioni ammesse sono quelle numerate."""

SCHEMA_SCELTA = {
    "type": "object",
    "properties": {"scelta": {"type": "integer"}, "motivo": {"type": "string"}},
    "required": ["scelta", "motivo"], "additionalProperties": False,
}


# ---------- gate: ambito e autorizzazione ----------

def leggi_incarico(testo: str):
    """(Ambito, autorizzato: bool, problema: str|None). `problema` ≠ None = non si scansiona."""
    t = testo or ""
    m_amb, m_aut = _RE_AMBITO.search(t), _RE_AUTORIZZATO.search(t)
    if not m_amb or not m_aut:
        return None, False, ISTRUZIONE
    if m_aut.group(1).strip().lower().rstrip(".!") not in _AFFERMATIVI:
        return None, False, ("L'autorizzazione non è confermata. Scrivi `AUTORIZZATO: sì` solo se hai "
                             "davvero il permesso di scansionare l'ambito indicato.")
    try:
        ambito = SR.Ambito.da_testo(m_amb.group(1))
    except SR.ErroreScansione as e:
        return None, False, f"Ambito non valido: {e}"
    return ambito, True, None


# ---------- pianificatore deterministico ----------

def _stato_iniziale(ambito: SR.Ambito) -> dict:
    vivi = [str(r.network_address) for r in ambito.reti if r.num_addresses == 1]
    vivi += list(ambito.host)
    return {"ambito": ambito, "vivi": vivi, "porte": {}, "scoperte": set(),
            "porte_fatte": set(), "dett_fatte": {}, "fatte": set(), "motivi": []}


def candidati(stato: dict) -> list[dict]:
    """Le sole azioni sensate adesso, nell'ordine scoperta → porte → dettaglio."""
    out: list[dict] = []
    for r in stato["ambito"].reti:
        if r.num_addresses > 1 and str(r) not in stato["scoperte"]:
            out.append({"azione": "scopri_host", "bersaglio": str(r),
                        "etichetta": f"Scopri gli host vivi nella rete {r}"})
    for h in stato["vivi"]:
        if h not in stato["porte_fatte"]:
            out.append({"azione": "porte_comuni", "bersaglio": h,
                        "etichetta": f"Scansiona le porte comuni di {h}"})
    for h, porte in stato["porte"].items():
        sensibili = [p["porta"] for p in porte.values() if NMAP.valuta_porta(p)["sensibile"]]
        manca = [n for n in sensibili if n not in stato["dett_fatte"].get(h, set())]
        if manca:
            out.append({"azione": "dettaglio_servizio", "bersaglio": h, "porte": ",".join(map(str, manca)),
                        "etichetta": f"Dettaglio dei servizi sensibili di {h} (porte {','.join(map(str, manca))})"})
    return out


def _assorbi(stato: dict, az: dict, esito: SR.EsitoScansione) -> None:
    if az["azione"] == "scopri_host":
        stato["scoperte"].add(az["bersaglio"])
        for h in host_vivi_da_uscita(esito.uscita):
            if stato["ambito"].contiene(h) and h not in stato["vivi"]:
                stato["vivi"].append(h)
    elif az["azione"] in ("porte_comuni", "porte_tutte"):
        stato["porte_fatte"].add(az["bersaglio"])
        _registra_porte(stato, az["bersaglio"], esito.porte)
    elif az["azione"] == "dettaglio_servizio":
        fatte = stato["dett_fatte"].setdefault(az["bersaglio"], set())
        fatte.update(int(x) for x in az["porte"].split(",") if x.isdigit())
        _registra_porte(stato, az["bersaglio"], esito.porte)


def _registra_porte(stato: dict, bersaglio: str, porte: list[dict]) -> None:
    for p in porte:
        if not str(p.get("stato", "")).startswith("open"):
            continue
        host = p.get("host") or bersaglio
        stato["porte"].setdefault(host, {})[p["porta"]] = p


def host_vivi_da_uscita(uscita: str) -> list[str]:
    """Host dichiarati vivi da «Nmap scan report for …» (parentesi = IP; altrimenti il token)."""
    out = []
    for riga in (uscita or "").splitlines():
        if "[host down]" in riga.lower():
            continue
        m = _RE_REPORT_HOST.match(riga)
        if not m:
            continue
        host = (m.group(1) or m.group(2) or "").strip()
        if host and host not in out:
            out.append(host)
    return out


# ---------- scelta del modello (fra i candidati) ----------

def _fatti_testo(stato: dict) -> str:
    righe = [f"Ambito autorizzato: {stato['ambito'].grezzo}",
             f"Host vivi finora: {', '.join(stato['vivi'][:MAX_HOST_IN_PROMPT]) or 'nessuno ancora'}"]
    for h, porte in list(stato["porte"].items())[:MAX_HOST_IN_PROMPT]:
        aperte = [p for p in porte.values() if str(p.get("stato", "")).startswith("open")]
        righe.append(f"{h}: " + (", ".join(f"{p['porta']}/{NMAP.nome_servizio(p)}" for p in aperte) or "nessuna porta aperta"))
    return "\n".join(righe)


def _elenco(cand: list[dict]) -> str:
    return "\n".join(f"{i}. {c['etichetta']}" for i, c in enumerate(cand))


def _scegli(motore, modello, stato, cand, num_ctx, traccia) -> tuple[int, str]:
    """(indice del candidato, motivo). Fail-safe: 0 e una nota se il modello non risponde bene."""
    if len(cand) == 1:
        return 0, "unica azione sensata rimasta"
    utente = (f"AMBITO: {stato['ambito'].grezzo}\n\nFATTI RACCOLTI:\n{_fatti_testo(stato)}\n\n"
              f"AZIONI POSSIBILI:\n{_elenco(cand)}\n\nScegli il numero della prossima azione.")
    messaggi = [{"role": "system", "content": PROMPT_SCELTA}, {"role": "user", "content": utente}]
    kw = {"temperatura": 0.0, "max_token": MAX_TOKEN, "timeout": TIMEOUT, "schema_json": SCHEMA_SCELTA}
    if getattr(motore, "tipo", None) == "ollama":
        kw["finestra"] = finestra_a_gradini(stima_token_prudente(messaggi), MAX_TOKEN, num_ctx)
    if traccia is not None:
        kw["traccia"] = traccia
    try:
        testo, _ = chat_completa(motore, modello, messaggi, **kw)
        dati = estrai_json(testo or "")
        scelta = int(dati["scelta"])
        if 0 <= scelta < len(cand):
            return scelta, str(dati.get("motivo") or "").strip()[:200] or "scelta dal modello"
    except Exception:  # noqa: BLE001 — fail-safe: pianificazione deterministica
        pass
    return 0, "scelta deterministica (il modello non ha indicato un'azione valida)"


# ---------- proposta di sfruttamento (confine duro) ----------

MAX_PROBLEMI_SPIEGATI = 20
LOTTO_SPIEGAZIONI = 5
MAX_TOKEN_SPIEGA = 2200
CAMPI_SPIEGA = ("meccanismo_sfruttamento", "impatto", "prerequisiti", "verifica_controllata", "rimedio")
# Contenuti che non devono mai comparire: payload/exploit pronti all'uso o affermazioni di esecuzione.
_VIETATO = re.compile(
    r"msfvenom|meterpreter|reverse\s*shell|/bin/sh|\bnc\s+-e|ncat\s+-e|powershell\s+-e|-enc\s|base64\s+-d"
    r"|bash\s+-i|mkfifo|\bexploit/[\w/]+|use\s+exploit|set\s+payload", re.I)
_ESECUZIONE = re.compile(r"\bho eseguit|\bho lanciat|abbiamo eseguit|exploit riuscit|scansione effettuat|ho sfruttat|"
                         r"\bI (?:ran|executed|launched)\b", re.I)
_FENCE = re.compile(r"```.*?```", re.S)

DISCLAIMER = ("_Verice non ha eseguito alcun exploit: le voci «verifica controllata» sono controlli "
              "diagnostici a impatto minimo che puoi scegliere di lanciare tu, nel perimetro autorizzato._")

PROMPT_SFRUTTAMENTO = """Sei un consulente per un penetration test AUTORIZZATO. Per ogni servizio nell'elenco FATTI spieghi, in italiano, come POTREBBE essere sfruttato, l'impatto, i prerequisiti, i riferimenti (CVE/CWE o nome della tecnica), una verifica controllata a impatto minimo e il rimedio.
Regole che non si possono sospendere:
1. Usa SOLO i FATTI dati (host, porta, servizio, versione). Non inventare versioni, CVE o risultati; se un dato manca, dillo.
2. NON scrivere exploit pronti all'uso, payload, reverse shell, comandi di attacco o codice eseguibile. Descrivi a parole. Niente tecniche per eludere le difese.
3. «verifica_controllata» è un controllo diagnostico a impatto minimo (es.: «verificare se SMB consente sessioni anonime»), MAI un attacco.
4. Non dire mai di aver eseguito o lanciato qualcosa: tu non esegui nulla.
5. Rispondi SOLO in JSON secondo lo schema, usando l'id di ogni servizio."""

SCHEMA_SFRUTTAMENTO = {
    "type": "object",
    "properties": {"spiegazioni": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "string"},
                       "meccanismo_sfruttamento": {"type": "string"}, "impatto": {"type": "string"},
                       "prerequisiti": {"type": "string"},
                       "riferimenti": {"type": "array", "items": {"type": "string"}},
                       "verifica_controllata": {"type": "string"}, "rimedio": {"type": "string"}},
        "required": ["id", *CAMPI_SPIEGA, "riferimenti"], "additionalProperties": False}}},
    "required": ["spiegazioni"], "additionalProperties": False,
}


def guida_deterministica(prob: dict) -> dict:
    """Ripiego senza modello: quel che le regole di `nmap.valuta_porta` già sanno dire."""
    return {"meccanismo_sfruttamento": prob["motivo"], "impatto": "", "prerequisiti": "",
            "riferimenti": [prob["cwe"]] if prob.get("cwe") else [],
            "verifica_controllata": "", "rimedio": prob["rimedio"], "_origine": "regole"}


def _problematica(g: dict) -> bool:
    for c in CAMPI_SPIEGA:
        t = str(g.get(c) or "")
        if _VIETATO.search(t) or _ESECUZIONE.search(t):
            return True
    return False


def _ripulisci(g: dict) -> dict:
    """Toglie i blocchi di codice e accorcia; NON corregge contenuti vietati (quelli fanno scartare)."""
    out = {}
    for c in CAMPI_SPIEGA:
        t = _FENCE.sub("[omesso]", str(g.get(c) or "")).strip()
        out[c] = t[:600]
    rif = g.get("riferimenti") or []
    out["riferimenti"] = [str(r)[:80] for r in rif][:8] if isinstance(rif, list) else []
    out["_origine"] = "modello"
    return out


def spiega_sfruttamento(motore, modello, problemi_lista, *, num_ctx=None, traccia=None):
    """{id: guida} per i problemi. Fail-safe: un lotto che fallisce, un id mancante o una spiegazione
    con payload/esecuzione → ripiego deterministico per quei problemi. (guide, avvisi)."""
    da_spiegare = problemi_lista[:MAX_PROBLEMI_SPIEGATI]
    guide = {p["id"]: guida_deterministica(p) for p in problemi_lista}
    avvisi = []
    for i in range(0, len(da_spiegare), LOTTO_SPIEGAZIONI):
        lotto = da_spiegare[i:i + LOTTO_SPIEGAZIONI]
        fatti = "\n".join(f"- id {p['id']}: host {p['host']}, porta {p['porta']}, servizio {p['nome']}"
                          f", versione {p['versione'] or 'ignota'}" for p in lotto)
        messaggi = [{"role": "system", "content": PROMPT_SFRUTTAMENTO},
                    {"role": "user", "content": f"FATTI:\n{fatti}\n\nSpiega ciascun id."}]
        kw = {"temperatura": 0.0, "max_token": MAX_TOKEN_SPIEGA, "timeout": TIMEOUT,
              "schema_json": SCHEMA_SFRUTTAMENTO}
        if getattr(motore, "tipo", None) == "ollama":
            kw["finestra"] = finestra_a_gradini(stima_token_prudente(messaggi), MAX_TOKEN_SPIEGA, num_ctx)
        if traccia is not None:
            kw["traccia"] = traccia
        validi = {p["id"] for p in lotto}
        try:
            testo, _ = chat_completa(motore, modello, messaggi, **kw)
            dati = estrai_json(testo or "")
            viste = set()
            for s in (dati or {}).get("spiegazioni") or []:
                sid = str(s.get("id") or "")
                if sid not in validi or sid in viste:
                    continue                     # id inventato o ripetuto: ignorato
                viste.add(sid)
                if _problematica(s):
                    avvisi.append(f"spiegazione di {sid} scartata (conteneva un exploit/payload o affermava un'esecuzione)")
                    continue
                guide[sid] = _ripulisci(s)
            manca = validi - viste
            if manca:
                avvisi.append(f"spiegazione non data dal modello per {', '.join(sorted(manca))}: uso le regole")
        except Exception as e:  # noqa: BLE001 — fail-safe: restano le guide deterministiche
            avvisi.append(f"lotto di spiegazioni fallito ({type(e).__name__}): uso le regole")
    return guide, avvisi


# ---------- ciclo ----------

def esegui(motore, modello: str, testo: str, opzioni: dict, *, num_ctx: int | None = None,
           traccia=None, orologio=time.monotonic):
    profilo = opzioni.get("profondita") if opzioni.get("profondita") in SR.PROFILI else "standard"
    ambito, _autorizzato, problema = leggi_incarico(testo)
    if problema:
        yield {"tipo": "testo", "testo": problema}
        yield {"tipo": "fine"}
        return
    if not SR.nmap_presente():
        yield {"tipo": "testo", "testo": NMAP_ASSENTE}
        yield {"tipo": "fine"}
        return

    stato = _stato_iniziale(ambito)
    avvisi: list[str] = []
    inizio = orologio()
    passo = 0
    while passo < MAX_PASSI and orologio() - inizio < MAX_SECONDI:
        cand = candidati(stato)
        if not cand:
            break
        passo += 1
        yield {"tipo": "stato", "testo": f"Recon attivo · passo {passo} · scelgo la prossima azione…",
               "passo": passo, "passi": MAX_PASSI}
        scelta, motivo = _scegli(motore, modello, stato, cand, num_ctx, traccia)
        az = cand[scelta]
        chiave = (az["azione"], az["bersaglio"], az.get("porte"))
        if chiave in stato["fatte"]:
            break
        stato["fatte"].add(chiave)
        stato["motivi"].append((az, motivo))
        yield {"tipo": "stato", "testo": f"Recon attivo · {az['etichetta']}", "passo": passo, "passi": MAX_PASSI}
        try:
            esito = SR.scansiona(az["azione"], az["bersaglio"], ambito, profilo=profilo, porte=az.get("porte"))
        except SR.ErroreScansione as e:
            avvisi.append(f"azione rifiutata ({az['azione']} {az['bersaglio']}): {e}")
            continue
        if esito.stato == "assente":
            yield {"tipo": "testo", "testo": NMAP_ASSENTE}
            yield {"tipo": "fine"}
            return
        if esito.stato != "ok":
            avvisi.append(f"{az['azione']} su {az['bersaglio']}: {esito.stato}"
                          + (f" — {esito.errori[:120]}" if esito.errori else ""))
        _assorbi(stato, az, esito)

    probl = problemi(stato)
    guide, avvisi_spiega = ({}, [])
    if probl:
        yield {"tipo": "stato", "testo": "Recon attivo · spiego come i problemi potrebbero essere sfruttati…",
               "passo": passo, "passi": MAX_PASSI}
        guide, avvisi_spiega = spiega_sfruttamento(motore, modello, probl, num_ctx=num_ctx, traccia=traccia)

    yield {"tipo": "stato", "testo": "Recon attivo · scrivo il rapporto…", "passo": passo, "passi": MAX_PASSI}
    tutti_avvisi = avvisi + avvisi_spiega
    report = riepilogo(stato, tutti_avvisi, passo, probl, guide)
    yield {"tipo": "testo", "testo": report}
    artefatti = [{"nome": "recon_attivo.md", "contenuto": report},
                 {"nome": "recon_attivo.json",
                  "contenuto": json.dumps(esporta(stato, probl, guide, tutti_avvisi), ensure_ascii=False, indent=2)}]
    yield {"tipo": "fine", "recon": telemetria(stato, passo, orologio() - inizio, guide),
           "artefatti": artefatti}


# ---------- rapporto (Fase B: fatti + gravità deterministica) ----------

def problemi(stato: dict) -> list[dict]:
    """Le porte aperte sensibili, come problemi ordinati per gravità (riuso `nmap.valuta_porta`),
    ciascuno con un id stabile «R1», «R2»… per abbinare la spiegazione del modello."""
    sev = {"critica": 0, "alta": 1, "media": 2, "bassa": 3}
    out = []
    for host, porte in stato["porte"].items():
        for p in porte.values():
            if not str(p.get("stato", "")).startswith("open"):
                continue
            v = NMAP.valuta_porta(p)
            if v["sensibile"]:
                out.append({"host": host, "porta": p["porta"], "servizio": NMAP.nome_servizio(p),
                            "versione": EV.maschera_credenziali(p.get("versione") or ""), **v})
    out.sort(key=lambda x: (sev.get(x["severita"], 9), x["host"], x["porta"]))
    for i, x in enumerate(out, 1):
        x["id"] = f"R{i}"
    return out


def riepilogo(stato: dict, avvisi: list[str], passi: int, probl: list[dict] | None = None,
              guide: dict | None = None) -> str:
    probl = problemi(stato) if probl is None else probl
    guide = guide or {}
    aperte = sum(1 for porte in stato["porte"].values()
                 for p in porte.values() if str(p.get("stato", "")).startswith("open"))
    r = [f"## Ricognizione attiva — {stato['ambito'].grezzo}",
         f"{passi} azioni, {len(stato['vivi'])} host, {aperte} porte aperte, {len(probl)} servizi sensibili.", ""]
    if stato["motivi"]:
        r.append("### Azioni eseguite")
        r += [f"- {az['etichetta']} — _{motivo}_" for az, motivo in stato["motivi"]]
        r.append("")
    if probl:
        r.append("### Servizi da attenzionare")
        r.append("| # | Host | Porta | Servizio | Versione | Gravità | Perché |")
        r.append("|---|---|---|---|---|---|---|")
        for x in probl:
            r.append(f"| {x['id']} | {x['host']} | {x['porta']} | {x['nome']} | {x['versione'] or '—'} | "
                     f"{x['severita']} | {x['motivo']} |")
        r += ["", "### Come potrebbe essere sfruttato e come verificarlo", DISCLAIMER, ""]
        for x in probl:
            g = guide.get(x["id"], guida_deterministica(x))
            r.append(f"**{x['id']} · {x['host']}:{x['porta']} {x['nome']} ({x['severita']})**")
            if g.get("meccanismo_sfruttamento"):
                r.append(f"- Meccanismo: {g['meccanismo_sfruttamento']}")
            if g.get("impatto"):
                r.append(f"- Impatto: {g['impatto']}")
            if g.get("prerequisiti"):
                r.append(f"- Prerequisiti: {g['prerequisiti']}")
            if g.get("verifica_controllata"):
                r.append(f"- Verifica controllata: {g['verifica_controllata']}")
            if g.get("riferimenti"):
                r.append(f"- Riferimenti: {', '.join(g['riferimenti'])}")
            if g.get("rimedio"):
                r.append(f"- Rimedio: {g['rimedio']}")
            r.append("")
    else:
        r.append("Nessun servizio nell'elenco di quelli che di solito non vanno esposti.\n")
    if avvisi:
        r.append("### Avvisi")
        r += [f"- {a}" for a in avvisi]
    return "\n".join(r)


def esporta(stato: dict, probl: list[dict], guide: dict, avvisi: list[str]) -> dict:
    """Il rapporto strutturato, per il file scaricabile `recon_attivo.json` (artefatto locale)."""
    return {
        "ambito": stato["ambito"].grezzo,
        "host_vivi": list(stato["vivi"]),
        "azioni": [{"azione": az["azione"], "bersaglio": az["bersaglio"], "porte": az.get("porte"), "motivo": m}
                   for az, m in stato["motivi"]],
        "problemi": [{**{k: x[k] for k in ("id", "host", "porta", "nome", "servizio", "versione", "severita", "motivo", "cwe")},
                      "sfruttamento": guide.get(x["id"], guida_deterministica(x))} for x in probl],
        "avvisi": avvisi,
    }


def telemetria(stato: dict, passi: int, secondi: float, guide: dict | None = None) -> dict:
    guide = guide or {}
    dal_modello = sum(1 for g in guide.values() if g.get("_origine") == "modello")
    return {"passi": passi, "host": len(stato["vivi"]), "problemi": len(problemi(stato)),
            "spiegazioni_dal_modello": dal_modello, "secondi": round(secondi, 1)}
