"""
Titoli delle conversazioni (Blocco 1, 11/12).

- `provvisorio`: il titolo che la barra mostra subito, dal primo messaggio ripulito: niente
  blocchi di codice, niente file allegati incollati, niente righe di comando dei vestiti
  (SYSTEM:, CANARY:, SONDA:…), niente Markdown.
- `deterministico`: per i vestiti strutturati, un titolo che si costruisce dalle scelte del
  messaggio, senza chiamare il modello (zero token in più), es. «AI Pentester · Agenti · gemma4:12b».
- `messaggi_titolo` / `pulisci_generato`: per Chat, la piccola richiesta al modello
  (già caricato) che propone 3-6 parole dopo la prima risposta, e la pulizia di ciò che risponde.

Un titolo scelto a mano (`titolo_manuale` nella conversazione) non si sovrascrive mai: lo
controlla `conversazioni.Archivio`.
"""
import re

TITOLO_VUOTO = "Nuova conversazione"
MAX_TITOLO = 80

# Righe che sono comandi per un vestito, non l'argomento della conversazione.
_RIGA_COMANDO = re.compile(r"^\s*(?:SYSTEM|PROMPT|CANARY|SEGRETO|SONDA|SONDE|MUTA|MARCATORE|PATH|PERCORSO|FILE)\s*:", re.I)
_RECINTO = re.compile(r"^(\s*)(`{3,}|~{3,})([^\n]*)\n.*?^\1\2[`~]*[ \t]*$", re.M | re.S)
_RECINTO_APERTO = re.compile(r"^\s*(`{3,}|~{3,})[^\n]*\n.*\Z", re.M | re.S)   # mai chiuso: fino in fondo
_APERTURA_FILE = re.compile(r"^--- File (?:allegato|di progetto): (.+?) ---[ \t]*$", re.M)
_NOME_IN_RECINTO = re.compile(r"\bfile=(\S+)")
_MARKDOWN = re.compile(r"^\s{0,3}(?:#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)")

# Vestiti strutturati: il prefisso del titolo (spec del Blocco 1).
ETICHETTE = {"ai_pentester": "AI Pentester", "vuln_scanner": "Scanner", "pentester": "Pentester",
             "codice": "Programmatore", "grc": "Rapporto di rischio"}
# Chat: titolo proposto dal modello dopo la prima risposta.
MODI_TITOLO_MODELLO = frozenset({"chat"})


def _una_riga(testo: str) -> str:
    return " ".join((testo or "").split())


def accorcia(testo: str, massimo: int = MAX_TITOLO) -> str:
    riga = _una_riga(testo)
    return (riga[:massimo - 1].rstrip() + "…") if len(riga) > massimo else riga


def _estrai_e_rimuovi_file(testo: str) -> tuple[str, list[str]]:
    """Trova e rimuove blocchi `--- File ...: nome ---` ... `--- Fine file: nome ---` usando
    l'ultima chiusura disponibile per ciascun nome (così un file non può uscire dal blocco)."""
    t = testo or ""
    nomi, tagli = [], []
    pos = 0
    while True:
        m = _APERTURA_FILE.search(t, pos)
        if not m:
            break
        nome = m.group(1)
        chiusura_re = re.compile(rf"^--- Fine file: {re.escape(nome)} ---[ \t]*$", re.M)
        chiusure = list(chiusura_re.finditer(t, m.end()))
        if not chiusure:
            pos = m.end()
            continue
        fine = chiusure[-1].end()
        nomi.append(nome)
        tagli.append((m.start(), fine))
        pos = fine
    if not tagli:
        return t, []
    parti, cur = [], 0
    for inizio, fine in tagli:
        parti.append(t[cur:inizio])
        parti.append(" ")
        cur = fine
    parti.append(t[cur:])
    return "".join(parti), nomi


def _nomi_file(testo: str) -> list[str]:
    _, nomi = _estrai_e_rimuovi_file(testo)
    for m in _RECINTO.finditer(testo or ""):
        n = _NOME_IN_RECINTO.search(m.group(3))
        if n:
            nomi.append(n.group(1))
    return list(dict.fromkeys(nomi))


def pulisci(testo: str) -> str:
    """Il testo del messaggio senza codice, file incollati, comandi dei vestiti e Markdown, su
    una riga. Se non resta nulla: i nomi dei file allegati, se ci sono; altrimenti «»."""
    t = (testo or "").replace("\r\n", "\n").replace("\r", "\n")
    t, nomi_blocchi = _estrai_e_rimuovi_file(t)
    nomi = list(nomi_blocchi)
    for m in _RECINTO.finditer(t):
        n = _NOME_IN_RECINTO.search(m.group(3))
        if n:
            nomi.append(n.group(1))
    nomi = list(dict.fromkeys(nomi))
    t = _RECINTO.sub(" ", t)
    t = _RECINTO_APERTO.sub(" ", t)
    righe = []
    for riga in t.split("\n"):
        if _RIGA_COMANDO.match(riga):
            continue
        riga = _MARKDOWN.sub("", riga)
        riga = re.sub(r"[*_`~]{1,3}", "", riga)
        riga = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", riga)       # [testo](link) → testo
        if riga.strip():
            righe.append(riga.strip())
    pulito = _una_riga(" ".join(righe)).strip(" -:;,")
    return pulito or ", ".join(nomi)


def provvisorio(testo: str, nomi_allegati: list[str] | None = None) -> str:
    """Titolo subito al primo messaggio: testo ripulito, altrimenti i nomi degli allegati,
    altrimenti `TITOLO_VUOTO` (così il messaggio seguente può riprovare)."""
    pulito = pulisci(testo)
    if not pulito and nomi_allegati:
        pulito = ", ".join(n for n in nomi_allegati if n)
    return accorcia(pulito, 60) if pulito else TITOLO_VUOTO


def _nome_valore(manifest: dict, opzione: str, valore) -> str:
    for o in (manifest or {}).get("opzioni_messaggio") or []:
        if o.get("id") == opzione:
            for v in o.get("valori") or []:
                if v.get("id") == valore:
                    return v.get("nome") or str(valore)
    return str(valore) if valore else ""


_PERCORSO = re.compile(r"""(?:^|\s)["']?((?:[A-Za-z]:[\\/]|[\\/]|~[\\/]|\.{1,2}[\\/])[^\n"']+?)["']?\s*$""", re.M)
_RIGA_PERCORSO = re.compile(r"""^\s*(?:PATH|PERCORSO)\s*:\s*["']?([^\n"']+?)["']?\s*$""", re.I | re.M)
# Il messaggio intero è un percorso relativo senza «./» («src/verice/locale.py»), come lo riconosce
# lo scanner: pezzi di lettere, cifre e «._-» separati da «/» o «\», niente sintassi di codice.
_SEGMENTO = r"[\w.-]+(?: [\w.-]+)*"
_PERCORSO_RELATIVO = re.compile(rf"""\A\s*["']?({_SEGMENTO}(?:[\\/]{_SEGMENTO})+[\\/]?)["']?\s*\Z""")


def _percorso_nel_testo(testo: str):
    """Il match del percorso nel messaggio (percorso al gruppo 1), o None."""
    t = testo or ""
    return _RIGA_PERCORSO.search(t) or _PERCORSO.search(t) or _PERCORSO_RELATIVO.match(t)


def _cartella_o_estratto(testo: str) -> str:
    """Scanner: il nome dell'ultima cartella (o file) di un percorso incollato; altrimenti il
    primo file allegato o incollato; altrimenti un estratto del testo."""
    m = _percorso_nel_testo(testo)
    if m:
        parti = [p for p in re.split(r"[\\/]+", m.group(1).strip()) if p and p not in (".", "..", "~")]
        if parti:
            return parti[-1]
    nomi = _nomi_file(testo)
    if nomi:
        return nomi[0]
    return pulisci(testo)


def deterministico(modo: str, manifest: dict | None, opzioni: dict | None, dettagli: dict | None,
                   testo: str, modello: str = "", campi: dict | None = None) -> str | None:
    """Titolo dei vestiti strutturati, senza modello. None per Chat e vestiti esterni."""
    if modo not in ETICHETTE:
        return None
    opzioni, dettagli, campi = opzioni or {}, dettagli or {}, campi or {}
    parti = [ETICHETTE[modo]]
    if modo == "ai_pentester":
        suite = dettagli.get("suite_eseguita") or dettagli.get("suite") or opzioni.get("suite")
        parti.append("Personalizzate" if suite == "personalizzate" else _nome_valore(manifest, "suite", suite))
        parti.append(dettagli.get("modello") or modello)
    elif modo == "vuln_scanner":
        parti.append(accorcia(_cartella_o_estratto(testo), 48))
    elif modo == "pentester":
        parti.append(_nome_valore(manifest, "fase", dettagli.get("fase") or opzioni.get("fase")))
        parti.append(_nome_valore(manifest, "perimetro", dettagli.get("perimetro") or opzioni.get("perimetro")))
    elif modo == "codice":
        # Programmatore v2: l'analisi di codice esistente prende il nome della cartella (o «file allegati»).
        if dettagli.get("modalita") == "analisi_repo" and dettagli.get("cartella"):
            parti.append("Analisi " + accorcia(str(dettagli["cartella"]), 40))
        elif dettagli.get("modalita") == "analisi_repo" and _percorso_nel_testo(testo):
            parti.append("Analisi " + accorcia(_cartella_o_estratto(testo), 40))
        else:
            parti.append(accorcia(pulisci(testo), 48))
    elif modo == "grc":
        parti.append(accorcia(campi.get("sistema") or pulisci(testo), 48))
    parti = [p for p in (_una_riga(x) for x in parti) if p]
    return accorcia(" · ".join(parti), MAX_TITOLO) if len(parti) > 1 else None


# ---------- titolo proposto dal modello (Chat) ----------

MAX_TOKEN_TITOLO = 24
ATTESA_TITOLO_S = 4.0
_SISTEMA_TITOLO = ("Scrivi il titolo di questa conversazione: da 3 a 6 parole, in italiano, che dicano "
                   "l'argomento. Rispondi solo con il titolo, senza virgolette, senza punto finale e senza "
                   "altre parole.")


def messaggi_titolo(domanda: str, risposta: str) -> list[dict]:
    """La richiesta per il titolo: domanda ripulita e inizio della risposta, accorciate (pochi
    caratteri: la risposta del modello deve arrivare in un attimo)."""
    d = pulisci(domanda)[:1200] or "(solo file allegati)"
    r = _una_riga(risposta)[:600]
    return [{"role": "system", "content": _SISTEMA_TITOLO},
            {"role": "user", "content": f"Domanda: {d}\n\nInizio della risposta: {r}\n\nTitolo:"}]


def pulisci_generato(testo: str) -> str | None:
    """Il titolo proposto dal modello, ripulito; None se non sembra un titolo (vuoto, troppo
    lungo, una frase intera): in quel caso resta quello provvisorio."""
    t = re.sub(r"<think(?:ing)?>.*?(?:</think(?:ing)?>|\Z)", " ", testo or "", flags=re.S | re.I)
    t = re.sub(r"^.*</think(?:ing)?>", " ", t, flags=re.S | re.I)
    if re.search(r"</?think", t, re.I):
        return None
    righe = [r.strip() for r in t.replace("\r", "\n").split("\n") if r.strip()]
    if not righe:
        return None
    t = re.sub(r"^(?:titolo|title)\s*[:：-]\s*", "", righe[0], flags=re.I)
    t = re.sub(r"[*_`#]+", "", t).strip(" \t\"'«»“”‘’.:;,!-")
    t = _una_riga(t)
    parole = t.split()
    if not parole or len(parole) > 8 or len(t) > 60:
        return None
    return t[0].upper() + t[1:]
