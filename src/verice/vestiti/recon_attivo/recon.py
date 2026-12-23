"""
Recon attivo: ciclo di ricognizione autonomo «AI-assisted».

A differenza degli altri vestiti di sicurezza, questo SI COLLEGA: lancia nmap (via
`_sicurezza/scansione_rete.py`, l'unico punto guardato) verso un bersaglio AUTORIZZATO.

Autonomo ma limitato per costruzione:
- un **pianificatore deterministico** (`candidati`) calcola, dallo stato dei fatti, le sole azioni
  sensate del menu chiuso (scopri host → porte comuni → dettaglio dei servizi sensibili e web);
- prima si capisce **che sistema è** (`identificazione.py`, regole fisse): un contatto leggero, poi le porte.
  Se gli indizi non bastano si chiede all'esperto e il lavoro resta in sospeso fino alla sua risposta;
- dopo ogni scansione si controlla che l'host **risponda ancora**: se smette, è un fatto da rapporto, non un
  errore da nascondere (nmap esce con codice 0 anche davanti a un host morto);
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
from collections import OrderedDict
from datetime import datetime

from ...motori import chat_completa, estrai_json, finestra_a_gradini, stima_token_prudente
from ...strumenti import COME_INSTALLARE
from .._sicurezza import nmap as NMAP
from .._sicurezza import scansione_rete as SR
from ..pentester import evidenze as EV
from . import identificazione as ID

MAX_PASSI = 16
MAX_SECONDI = 1200
MAX_TOKEN = 400                       # la scelta è un JSON minuscolo
TIMEOUT = 120
MAX_HOST_IN_PROMPT = 40               # host elencati al modello (come i tetti di pentester.py)
MAX_PORTE_RICONTROLLO = 20            # porte note riprovate dopo ogni scansione
ATTESA_RIPROVA = 5                    # s prima di ridire «non risponde»: può essere un limite di connessioni
ATTESE_RIPRESA = (20, 20, 20)         # s concessi a un prototipo per riavviarsi
MAX_SOSPESI = 20                      # conversazioni in attesa di risposta, in memoria

_RE_AMBITO = re.compile(r"^[ \t]*(?:AMBITO|BERSAGLIO|SCOPE|TARGET)[ \t]*:[ \t]*(.+?)[ \t]*$", re.I | re.M)
_RE_AUTORIZZATO = re.compile(r"^[ \t]*(?:AUTORIZZATO|AUTHORIZED)[ \t]*:[ \t]*(.+?)[ \t]*$", re.I | re.M)
_RE_PROTOTIPO = re.compile(r"^[ \t]*(?:PROTOTIPO|PROTOTYPE)[ \t]*:[ \t]*(.+?)[ \t]*$", re.I | re.M)
_RE_ANNULLA = re.compile(r"^\W*(?:annulla|ferma(?:ti)?|stop|basta|cancel)\W*$", re.I)
_AFFERMATIVI = frozenset({
    "sì", "si", "yes", "y", "true", "autorizzo", "confermo", "ok",
    "ho l'autorizzazione", "autorizzata", "autorizzato",
})
_RE_REPORT_HOST = re.compile(r"^Nmap scan report for (?:.*\(([^)]+)\)|(\S+))", re.M)

ISTRUZIONE = (
    "Per avviare una ricognizione servono, nel messaggio, l'ambito autorizzato e la conferma esplicita "
    "di avere l'autorizzazione. Esempio:\n\n```\nAMBITO: 192.0.2.0/24\nAUTORIZZATO: sì\n```\n\n"
    "Se sai già che sistema è, aggiungi `SISTEMA: PLC` (o server, router…). Se è un prototipo che può "
    "bloccarsi senza danni, aggiungi `PROTOTIPO: sì`.\n\n"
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


def e_prototipo(testo: str) -> bool:
    m = _RE_PROTOTIPO.search(testo or "")
    return bool(m) and m.group(1).strip().lower().rstrip(".!") in _AFFERMATIVI


# ---------- pianificatore deterministico ----------

def _stato_iniziale(ambito: SR.Ambito) -> dict:
    vivi = [str(r.network_address) for r in ambito.reti if r.num_addresses == 1]
    vivi += list(ambito.host)
    return {"ambito": ambito, "vivi": vivi, "porte": {}, "scoperte": set(),
            "porte_fatte": set(), "dett_fatte": {}, "fatte": set(), "motivi": [],
            "contattati": set(), "note": {}, "dichiarati": {}, "chiesti": set(), "prototipo": False,
            "fermi": set(), "cadute": {}, "eventi": [], "muti": set(), "chiede": True}


def sistema_di(stato: dict, host: str) -> dict:
    """Che sistema è l'host: la parola dell'esperto se c'è, altrimenti le regole. Una dichiarazione senza
    host vale per il bersaglio unico, o per gli host che le regole non riconoscono."""
    prove = ID.raccogli(list(stato["porte"].get(host, {}).values()), stato["note"].get(host, []))
    detti = stato["dichiarati"]
    if host in detti:
        return ID.classifica(prove, detti[host])
    s = ID.classifica(prove)
    return ID.classifica(prove, detti[None]) if None in detti and (s["certezza"] == "incerto" or
                                                                   len(stato["vivi"]) == 1) else s


def delicato(stato: dict, host: str) -> bool:
    """Un sistema (forse) industriale si scansiona a fondo solo se l'esperto dice che è un prototipo."""
    if stato["prototipo"]:
        return False
    s = sistema_di(stato, host)
    if s["certezza"] == "esperto" and s["tipo"] != ID.SCONOSCIUTO:
        return s["tipo"] == "industriale"
    return ID.forse_industriale(ID.raccogli(list(stato["porte"].get(host, {}).values()),
                                            stato["note"].get(host, [])))


def da_chiedere(stato: dict) -> list[str]:
    """Host con almeno una porta aperta, mai chiesti, di cui non si sa che cosa siano. Vuoto se non c'è una
    conversazione in cui chiedere: si va avanti e il rapporto li dice «non identificati»."""
    if not stato["chiede"]:
        return []
    return [h for h in stato["vivi"] if stato["porte"].get(h) and h not in stato["chiesti"]
            and h not in stato["fermi"]
            and (sistema_di(stato, h)["certezza"] == "incerto" or delicato(stato, h))]


def candidati(stato: dict) -> list[dict]:
    """Le sole azioni sensate adesso, nell'ordine scoperta → porte → dettaglio."""
    out: list[dict] = []
    for r in stato["ambito"].reti:
        if r.num_addresses > 1 and str(r) not in stato["scoperte"]:
            out.append({"azione": "scopri_host", "bersaglio": str(r),
                        "etichetta": f"Scopri gli host vivi nella rete {r}"})
    for h in stato["vivi"]:
        if h not in stato["porte_fatte"] and h not in stato["fermi"] and not delicato(stato, h):
            out.append({"azione": "porte_comuni", "bersaglio": h,
                        "etichetta": f"Scansiona le porte comuni di {h}"})
    in_attesa = set(da_chiedere(stato))
    for h, porte in stato["porte"].items():
        if h not in stato["porte_fatte"] or h in stato["fermi"] or h in in_attesa or delicato(stato, h):
            continue
        sensibili = [p["porta"] for p in porte.values() if NMAP.valuta_porta(p)["sensibile"] or ID.e_web(p)]
        manca = [n for n in sensibili if n not in stato["dett_fatte"].get(h, set())]
        if manca:
            out.append({"azione": "dettaglio_servizio", "bersaglio": h, "porte": ",".join(map(str, manca)),
                        "etichetta": f"Dettaglio dei servizi di {h} (porte {','.join(map(str, manca))})"})
    # Tutte le 65.535 porte solo se resta tempo, su un bersaglio unico e su richiesta («Approfondita»).
    if not out and stato.get("tutte") and len(stato["vivi"]) == 1:
        h = stato["vivi"][0]
        if h in stato["porte_fatte"] and h not in stato["fermi"] and h not in in_attesa \
                and not delicato(stato, h) and ("porte_tutte", h, None) not in stato["fatte"]:
            out.append({"azione": "porte_tutte", "bersaglio": h, "etichetta": f"Scansiona tutte le porte TCP di {h}"})
    return out


def _assorbi(stato: dict, az: dict, esito: SR.EsitoScansione) -> None:
    if az["azione"] != "scopri_host":
        nota = NMAP.indizi(esito.uscita)
        stato["note"].setdefault(az["bersaglio"], []).append(nota)
    if az["azione"] == "scopri_host":
        stato["scoperte"].add(az["bersaglio"])
        for h in host_vivi_da_uscita(esito.uscita):
            if stato["ambito"].contiene(h) and h not in stato["vivi"]:
                stato["vivi"].append(h)
    elif az["azione"] == "contatto":
        _registra_porte(stato, az["bersaglio"], esito.porte)
    elif az["azione"] in ("porte_comuni", "porte_tutte"):
        stato["porte_fatte"].add(az["bersaglio"])
        _registra_porte(stato, az["bersaglio"], esito.porte)
        if not stato["porte"].get(az["bersaglio"]) and not any(n["porte_chiuse"] for n in stato["note"][az["bersaglio"]]):
            stato["muti"].add(az["bersaglio"])
    elif az["azione"] == "dettaglio_servizio":
        fatte = stato["dett_fatte"].setdefault(az["bersaglio"], set())
        fatte.update(int(x) for x in az["porte"].split(",") if x.isdigit())
        _registra_porte(stato, az["bersaglio"], esito.porte)


def _registra_porte(stato: dict, bersaglio: str, porte: list[dict]) -> None:
    for p in porte:
        if not str(p.get("stato", "")).startswith("open"):
            continue
        # Queste azioni hanno un host solo: vale il nome che gli diamo noi. Di un bersaglio dato per nome nmap
        # scrive «nome (IP)», che non è nell'ambito e faceva rifiutare ogni scansione di dettaglio.
        stato["porte"].setdefault(bersaglio, {})[p["porta"]] = {**p, "host": bersaglio}


# ---------- risponde ancora? ----------

def _porte_vive(stato: dict, host: str, ambito, profilo: str) -> tuple[list[int], list[int], SR.EsitoScansione]:
    """(porte note, quelle ancora aperte, uscita) con una sola connessione per porta."""
    note = sorted(set(stato["porte"].get(host, {})) - stato["cadute"].get(host, set()))[:MAX_PORTE_RICONTROLLO]
    esito = SR.scansiona("contatto", host, ambito, profilo=profilo, porte=",".join(map(str, note)))
    return note, [p["porta"] for p in esito.porte if p["porta"] in note and p["stato"] == "open"], esito


def _estratto(testo: str) -> str:
    """L'uscita di nmap come prova: senza l'intestazione (contiene percorsi di questo computer)."""
    righe = [r for r in (testo or "").splitlines() if r.strip() and not r.startswith(("#", "WARNING: Could not import"))]
    return EV.maschera_credenziali("\n".join(righe))[-2000:]


def controlla_risposta(stato: dict, az: dict, esito: SR.EsitoScansione, profilo: str, *, dormi=time.sleep):
    """Dopo una scansione: le porte già viste aperte rispondono ancora? Generatore di eventi «stato»;
    ciò che è cambiato finisce in stato["eventi"], e un host che non torna in stato["fermi"]."""
    host, ambito = az["bersaglio"], stato["ambito"]
    if not set(stato["porte"].get(host, {})) - stato["cadute"].get(host, set()):
        return
    note, vive, prova = _porte_vive(stato, host, ambito, profilo)
    if prova.stato != "ok" or len(vive) == len(note):
        return
    ora, mute = datetime.now().astimezone().isoformat(timespec="seconds"), [n for n in note if n not in vive]
    yield {"tipo": "stato", "testo": f"Recon attivo · {host} non risponde come prima: ricontrollo…"}
    dormi(ATTESA_RIPROVA)
    note, vive, prova = _porte_vive(stato, host, ambito, profilo)
    attesa = ATTESA_RIPROVA
    evento = {"tipo": "non_risponde", "host": host, "ora": ora, "durante": az["etichetta"], "comando": " ".join(esito.comando),
              "porte_cadute": [n for n in note if n not in vive] or mute, "ripreso_dopo_s": None,
              "uscita_scansione": _estratto(esito.uscita), "errori_nmap": _estratto(esito.errori),
              "uscita_ricontrollo": _estratto(prova.uscita)}
    stato["eventi"].append(evento)
    if len(vive) == len(note):
        evento |= {"tipo": "interruzione", "ripreso_dopo_s": attesa}
        return
    if vive:
        evento["tipo"] = "servizi_caduti"
        stato["cadute"].setdefault(host, set()).update(evento["porte_cadute"])
        return
    for s in (ATTESE_RIPRESA if stato["prototipo"] else ()):
        yield {"tipo": "stato", "testo": f"Recon attivo · {host} non risponde: aspetto che si riavvii ({attesa} s)…"}
        dormi(s)
        attesa += s
        if _porte_vive(stato, host, ambito, profilo)[1]:
            evento["ripreso_dopo_s"] = attesa
            return
    stato["fermi"].add(host)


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
1. Usa SOLO i FATTI dati (host, porta, servizio, versione, tipo di sistema: da questo dipendono impatto e prerequisiti). Non inventare versioni, CVE o risultati; se un dato manca, dillo.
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
                          f", versione {p['versione'] or 'ignota'}, tipo di sistema: {p.get('sistema') or 'non identificato'}"
                          for p in lotto)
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


# ---------- domanda all'esperto e ripresa ----------

# Conversazione → lavoro in sospeso. Solo in memoria: contiene l'autorizzazione già data e i fatti della
# rete dell'utente, e dopo un riavvio di Verice una scansione vecchia non deve ripartire da sola.
_SOSPESI: OrderedDict = OrderedDict()

CHIEDI_PROTOTIPO = ("**I sistemi industriali possono bloccarsi con una scansione di versione o con gli script.** "
                    "Se è un prototipo che può fermarsi senza danni, scrivi `PROTOTIPO: sì`; altrimenti "
                    "`PROTOTIPO: no`, e mi fermo a ciò che ho già visto.")
NON_CAPITO = "Non ho capito la risposta, quindi non ho scansionato altro.\n\n"


def _sospendi(conversazione, lavoro: dict) -> None:
    if conversazione:
        _SOSPESI[conversazione] = lavoro
        while len(_SOSPESI) > MAX_SOSPESI:
            _SOSPESI.popitem(last=False)


def _domanda(stato: dict, ospiti: list[str]) -> str:
    sistemi = {h: sistema_di(stato, h) for h in ospiti}
    incerti = {h: x for h, x in sistemi.items() if x["certezza"] == "incerto"}
    parti = [ID.domanda(incerti)] if incerti else []
    if delicati := [h for h in ospiti if delicato(stato, h)]:
        parti.append(f"{', '.join(delicati)}: potrebbe essere un sistema industriale. {CHIEDI_PROTOTIPO}")
    return "\n\n".join(parti)


def applica_risposta(stato: dict, testo: str, ospiti: list[str]) -> bool:
    """Registra la risposta dell'esperto. False = non si capisce (e non si scansiona niente)."""
    secca = (testo or "").strip().lower().rstrip(".!")
    solo_prototipo = not any(sistema_di(stato, h)["certezza"] == "incerto" for h in ospiti
                             if h not in stato["fermi"])
    detto_prototipo = bool(_RE_PROTOTIPO.search(testo or "")) or (solo_prototipo and secca in _AFFERMATIVI | {"no"})
    if e_prototipo(testo) or (solo_prototipo and secca in _AFFERMATIVI):
        stato["prototipo"] = True
    risposte = ID.leggi_risposta(testo, ospiti)
    if not risposte and not detto_prototipo:
        return False
    for h in ospiti:
        detto = risposte.get(h) or risposte.get(None)
        if detto and detto != (ID.SCONOSCIUTO, ""):
            stato["dichiarati"][h] = detto
    # Un host che si era bloccato non è stato chiesto per il tipo: se torna, e serve, glielo si chiede.
    stato["chiesti"].update(h for h in ospiti if h not in stato["fermi"] or h in stato["dichiarati"])
    return True


# ---------- ciclo ----------

def _chiave(az: dict) -> tuple:
    return az["azione"], az["bersaglio"], az.get("porte")


def esegui(motore, modello: str, testo: str, opzioni: dict, *, num_ctx: int | None = None,
           traccia=None, orologio=time.monotonic, conversazione=None, dormi=time.sleep):
    lavoro = _SOSPESI.get(conversazione) if conversazione and not _RE_AMBITO.search(testo or "") else None
    fermati = False
    if lavoro:
        stato, profilo, avvisi = lavoro["stato"], lavoro["profilo"], lavoro["avvisi"]
        fermati = bool(_RE_ANNULLA.match(testo or ""))
        if not fermati and not applica_risposta(stato, testo, lavoro["ospiti"]):
            yield {"tipo": "testo", "testo": NON_CAPITO + lavoro["domanda"]}
            yield {"tipo": "fine"}
            return
        _SOSPESI.pop(conversazione, None)
    else:
        profilo = opzioni.get("profondita") if opzioni.get("profondita") in SR.PROFILI else "standard"
        ambito, _autorizzato, problema = leggi_incarico(testo)
        if problema:
            yield {"tipo": "testo", "testo": problema}
            yield {"tipo": "fine"}
            return
        _SOSPESI.pop(conversazione, None)
        stato, avvisi = _stato_iniziale(ambito), []
        stato["chiede"] = bool(conversazione)
        stato["prototipo"], stato["tutte"] = e_prototipo(testo), profilo == "approfondita"
        stato["dichiarati"] = {h: d for h, d in ID.leggi_risposta(testo, stato["vivi"], libera=False).items()
                               if d != (ID.SCONOSCIUTO, "")}
    if not SR.nmap_presente():
        yield {"tipo": "testo", "testo": NMAP_ASSENTE}
        yield {"tipo": "fine"}
        return

    ambito, inizio, passo = stato["ambito"], orologio(), 0
    if lavoro and not fermati and stato["prototipo"]:
        for h in sorted(stato["fermi"]):
            if _porte_vive(stato, h, ambito, profilo)[1]:
                stato["fermi"].discard(h)
            else:
                avvisi.append(f"{h}: ancora nessuna risposta, non è stato scansionato oltre")

    cand: list[dict] = []
    while not fermati:
        cand = [c for c in candidati(stato) if _chiave(c) not in stato["fatte"]]
        if not cand or passo >= MAX_PASSI or orologio() - inizio >= MAX_SECONDI:
            break
        passo += 1
        yield {"tipo": "stato", "testo": f"Recon attivo · passo {passo} · scelgo la prossima azione…",
               "passo": passo, "passi": MAX_PASSI}
        scelta, motivo = _scegli(motore, modello, stato, cand, num_ctx, traccia)
        az = cand[scelta]
        if az["azione"] == "porte_comuni" and az["bersaglio"] not in stato["contattati"]:
            # Primo contatto: senza -sV né script. Se sembra un sistema industriale, prima si chiede.
            h = az["bersaglio"]
            stato["contattati"].add(h)
            yield {"tipo": "stato", "testo": f"Recon attivo · primo contatto con {h}…", "passo": passo, "passi": MAX_PASSI}
            contatto = {"azione": "contatto", "bersaglio": h, "porte": ID.PORTE_CONTATTO, "etichetta": f"Primo contatto con {h}"}
            try:
                esito = SR.scansiona("contatto", h, ambito, profilo=profilo, porte=ID.PORTE_CONTATTO)
            except SR.ErroreScansione as e:
                stato["fatte"].add(_chiave(az))
                avvisi.append(f"azione rifiutata (contatto {h}): {e}")
                continue
            if esito.stato == "ok":
                _assorbi(stato, contatto, esito)
            stato["motivi"].append((contatto, "capire che sistema è prima di scansionarlo"))
            if delicato(stato, h):
                continue
        stato["fatte"].add(_chiave(az))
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
        elif NMAP.indizi(esito.uscita)["tempo_scaduto"]:
            avvisi.append(f"{az['etichetta']}: tempo scaduto, nmap ha saltato l'host. Il risultato è incompleto, non pulito")
        _assorbi(stato, az, esito)
        yield from controlla_risposta(stato, az, esito, profilo, dormi=dormi)

    ospiti = [] if fermati else da_chiedere(stato)
    if ospiti:
        domanda = _domanda(stato, ospiti)
        _sospendi(conversazione, {"stato": stato, "profilo": profilo, "avvisi": avvisi, "ospiti": ospiti, "domanda": domanda})
        yield {"tipo": "testo", "testo": domanda}
        yield {"tipo": "fine", "recon": telemetria(stato, passo, orologio() - inizio)}
        return
    if cand:
        avvisi.append(f"limite di {MAX_PASSI} azioni o {MAX_SECONDI // 60} minuti raggiunto: NON eseguite "
                      + "; ".join(c["etichetta"] for c in cand[:10]) + (" e altre" if len(cand) > 10 else ""))

    probl = problemi(stato)
    guide, avvisi_spiega = ({}, [])
    if probl:
        yield {"tipo": "stato", "testo": "Recon attivo · spiego come i problemi potrebbero essere sfruttati…",
               "passo": passo, "passi": MAX_PASSI}
        guide, avvisi_spiega = spiega_sfruttamento(motore, modello, probl, num_ctx=num_ctx, traccia=traccia)

    yield {"tipo": "stato", "testo": "Recon attivo · scrivo il rapporto…", "passo": passo, "passi": MAX_PASSI}
    tutti_avvisi = avvisi + avvisi_spiega
    if stato["fermi"] and not stato["prototipo"] and not fermati and conversazione:
        ospiti = sorted(stato["fermi"])
        domanda = (f"**{', '.join(ospiti)} ha smesso di rispondere e mi sono fermato.** Se è un prototipo che può "
                   "bloccarsi, riavvialo e scrivi `PROTOTIPO: sì`: riprendo da dove ero.")
        _sospendi(conversazione, {"stato": stato, "profilo": profilo, "avvisi": avvisi, "ospiti": ospiti, "domanda": domanda})
        tutti_avvisi = [*tutti_avvisi, domanda]
    report = riepilogo(stato, tutti_avvisi, len(stato["motivi"]), probl, guide)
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
        sistema = ID.nome(sistema_di(stato, host))
        for p in porte.values():
            if not str(p.get("stato", "")).startswith("open"):
                continue
            v = NMAP.valuta_porta(p)
            if v["sensibile"]:
                out.append({"host": host, "porta": p["porta"], "servizio": NMAP.nome_servizio(p),
                            "versione": EV.maschera_credenziali(p.get("versione") or ""),
                            "sistema": sistema, **v})
    out.sort(key=lambda x: (sev.get(x["severita"], 9), x["host"], x["porta"]))
    for i, x in enumerate(out, 1):
        x["id"] = f"R{i}"
    return out


_EVENTI = {
    "non_risponde": "ha smesso di rispondere",
    "servizi_caduti": "alcuni servizi hanno smesso di rispondere",
    "interruzione": "si è interrotto per qualche secondo e poi ha ripreso",
}


def _sezione_sistemi(stato: dict) -> list[str]:
    ospiti = [h for h in stato["vivi"] if stato["porte"].get(h)]
    if not ospiti:
        return []
    chi = {"esperto": "indicato dall'esperto", "regole": "dagli indizi", "incerto": "non identificato"}
    r = ["### Che sistemi sono", "| Host | Sistema | Come lo so | Indizi | In contrasto |", "|---|---|---|---|---|"]
    for h in ospiti:
        x = sistema_di(stato, h)
        r.append(f"| {h} | {ID.nome(x)} | {chi[x['certezza']]} | {'; '.join(x['a_favore'][:6]) or '—'} | "
                 f"{'; '.join(x['in_contrasto'][:4]) or '—'} |")
    return [*r, ""]


def _sezione_eventi(stato: dict) -> list[str]:
    if not stato["eventi"]:
        return []
    r = ["### Comportamento durante la scansione",
         "_Il momento coincide con la scansione, ma la causa non è provata: può essere un blocco del sistema, un "
         "riavvio o un firewall che ha chiuso le connessioni. Per confermarla, ripeti la stessa azione con i log "
         "del dispositivo aperti._", ""]
    for i, e in enumerate(stato["eventi"], 1):
        r.append(f"**E{i} · {e['host']}: {_EVENTI[e['tipo']]}** ({e['ora']})")
        r.append(f"- Durante: {e['durante']}")
        r.append(f"- Comando: `{e['comando']}`")
        r.append(f"- Porte che non rispondevano più: {', '.join(map(str, e['porte_cadute']))}")
        if e["ripreso_dopo_s"]:
            r.append(f"- Ripresa: entro circa {e['ripreso_dopo_s']} s")
        elif e["tipo"] == "non_risponde":
            r.append("- Ripresa: nessuna durante la scansione")
        if e["errori_nmap"]:
            r.append(f"- Errori di nmap: {' '.join(e['errori_nmap'].split())[:300]}")
        r += ["- Log del dispositivo: da allegare (Verice non li può leggere)",
              "- Uscita di nmap: in `recon_attivo.json`", ""]
    return r


def _non_scansionati(stato: dict) -> list[str]:
    out = [f"{h}: sembra un sistema industriale e manca `PROTOTIPO: sì`, quindi niente scansione di versione né script"
           for h in stato["vivi"] if h not in stato["fermi"] and stato["porte"].get(h) and delicato(stato, h)]
    return out + [f"{h}: nessuna porta ha risposto, nemmeno «chiusa». Può essere spento, bloccato o dietro un "
                  "firewall: non è un esito pulito" for h in sorted(stato["muti"])]


def riepilogo(stato: dict, avvisi: list[str], passi: int, probl: list[dict] | None = None,
              guide: dict | None = None) -> str:
    probl = problemi(stato) if probl is None else probl
    guide = guide or {}
    aperte = sum(1 for porte in stato["porte"].values()
                 for p in porte.values() if str(p.get("stato", "")).startswith("open"))
    r = [f"## Ricognizione attiva — {stato['ambito'].grezzo}",
         f"{passi} azioni, {len(stato['vivi'])} host, {aperte} porte aperte, {len(probl)} servizi sensibili.", ""]
    r += _sezione_sistemi(stato) + _sezione_eventi(stato)
    if mancano := _non_scansionati(stato):
        r += ["### Che cosa non è stato verificato", *(f"- {x}" for x in mancano), ""]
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
        "sistemi": {h: sistema_di(stato, h) for h in stato["vivi"] if stato["porte"].get(h)},
        "eventi": stato["eventi"],
        "non_verificati": _non_scansionati(stato),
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
