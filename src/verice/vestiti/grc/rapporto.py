"""
Modo «rapporto»: la regia del banco A (Regia 2.1, `src/regia/intera.py`) sui
documenti dell'utente, con il modello scelto nella barra in alto.

Perché la 2.1 e non la 3.1: sui tre compiti del banco A con gemma 26B la 3.1
spende dal 10 al 27% di chiamate in più e non ha dato rapporti migliori (a002:
7/8 criteri con un errore C2 contro 8/8 senza errori; una esecuzione per
compito, quindi è un indizio e non una misura). La 2.1 verifica già ogni
affermazione di assenza di protezioni contro le frasi più vicine dei documenti.

Il percorso:
1. i documenti caricati diventano pagine Markdown (`.md`/`.txt` così come
   sono; `.pdf`/`.docx` con docling in un processo a parte, senza rete, oppure
   con pypdf / python-docx se docling manca), tagliate ai titoli in pagine di
   al massimo ~5.000 token, perché la regia scarta una pagina più grande del
   suo tetto;
2. la richiesta è quella del banco A (a001), con il nome del sistema e
   l'ambito scritti dall'utente al posto di quelli di PX4;
3. la regia chiama il modello locale passo per passo (46-93 chiamate misurate
   con la 2.1 su a001 nel banco A, 50 nella prova dell'app del 4/12;
   budget 160), ogni chiamata con lo schema JSON imposto;
4. il rapporto si salva nella cartella dati e come messaggio della
   conversazione.

Un solo rapporto alla volta: due regie in parallelo sullo stesso modello locale
si contenderebbero la memoria e la cache del prefisso (e niente rapporto mentre il
modello prepara una bozza di metodologia, `generatore.py`).

Due modi (campo «modalita»):
- «crea» (predefinito): il documento. NIST con la Regia 2.1 del banco, invariata; le altre
  metodologie con la Regia 2.1 generica (`regia_metodologia.py`) o, se hanno fasi ordinate,
  fase per fase (`regia_fasi.RegiaFasi`);
- «revisiona»: una bozza dell'utente, caricata con i documenti del prodotto, controllata
  prima dal programma e poi sezione per sezione dal modello (`regia_fasi.RevisoreBozza`):
  rapporto di revisione .md e .json, anche come file scaricabili del messaggio.
Il documento di riferimento di una metodologia, se salvato (`riferimento.py`), si consulta
in entrambi i modi.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import httpx

from ... import allegati as AL
from ... import figure_doc as FD
from ... import motori as M
from ...conversazioni import adesso
from ...motori import Motore, Scaricamento, _client_locale, chat_stream, token_minimi
from ...artefatti import Artefatti
from . import definizioni as D
from . import riferimento as RF
from .generatore import Generatore

_RADICE = Path(__file__).resolve().parents[4]     # src/verice/vestiti/grc/ → radice del repo
if str(_RADICE / "src") not in sys.path:
    sys.path.insert(0, str(_RADICE / "src"))

METODOLOGIE = Path(__file__).parent / "metodologie"
# I dati della regia del banco A per la NIST (colonne della Table I-5 ed estratto): la NIST integrata
# (`definizioni.PREDEFINITA`) li usa così come sono, e i banchi li caricano con questo id.
METODOLOGIA_BANCO = "nist-sp800-30r1"
ESTENSIONI = (".md", ".markdown", ".txt", ".pdf", ".docx", ".csv", ".xlsx")
MAX_BYTE_FILE = 50 * 1024 * 1024
MAX_BYTE_TOTALI = 200 * 1024 * 1024
MAX_FILE = 40
# Tetto di una pagina, in caratteri. La regia stima 3,9 caratteri per token e con
# num_ctx 32768 dà alle pagine 22.768 token: pagine da ~5.000 token lasciano
# scegliere fra più pagine invece di prenderne due o tre enormi.
MAX_CARATTERI_PAGINA = 20_000
FINESTRA = 32768          # num_ctx dei run del banco A (a003@32k: 8/8, 0 sforamenti)
MAX_TOKEN = 8192
# Qui un prompt troncato è un errore bloccante, non un avviso: si tiene il limite largo di prima
# (10,0 caratteri per token) e non il 5,5 degli avvisi di motori.py. Righe di separatori e tabelle
# arrivano a 8,2 caratteri per token (gemma4, misurato il 10/12) e con 5,5 farebbero fallire a torto
# un rapporto. Il controllo esatto sulla finestra (letti + scritti ≥ num_ctx) resta attivo.
MAX_CARATTERI_PER_TOKEN_GRC = 10.0
TIMEOUT_CHIAMATA = 900
# Tetto di tempo della regia in Verice (il banco A resta a 5400 s). Su CPU, fascia T1, il
# 26B-A4B ha esaurito 5400 s a 53 chiamate su a001 (misura del 5/12/2026); l'utente
# vede l'avanzamento e può annullare, e restano i tetti di chiamate e token.
SECONDI_REGIA = 21600

RICHIESTA = """Sei un analista di sicurezza. Applica la metodologia NIST SP 800-30 Rev. 1
(estratto sotto) al sistema descritto dalla documentazione allegata
({sistema}), limitandoti a questo ambito: {ambito}
Scrivi in italiano una porzione di rapporto di valutazione del rischio con
esattamente queste sezioni, in quest'ordine, come titoli Markdown di livello 2:
## 1. Ambito e confine
## 2. Assunzioni e vincoli
## 3. Modello di rischio e approccio
## 4. Rischi avversari
## 5. Incertezze
## 6. Informazioni da fornire
Regole:
- La sezione 4 è una tabella Markdown con esattamente le 13 colonne della
  Table I-5, con le intestazioni in inglese come nell'estratto, una riga per
  evento di minaccia.
- Nelle colonne a scala usa solo i valori ammessi dall'estratto, in inglese.
  Overall Likelihood si ricava dalla Table G-5 e Risk dalla Table I-2.
- Ogni affermazione sul sistema deve citare la documentazione nel formato
  [fonte: file "frase copiata alla lettera dal file"].
  La frase dev'essere identica al testo del file e non deve contenere il
  carattere |, che spezzerebbe la tabella. Nella tabella, la
  colonna Vulnerabilities and Predisposing Conditions ha almeno una
  citazione per riga.
- Non attribuire al sistema protezioni che la documentazione non descrive.
  Se una protezione non è documentata, dillo come assenza.
- Le informazioni che non sono né nella documentazione né in questa
  richiesta (per esempio data, team, missione, tolleranza al rischio)
  non vanno inventate: scrivi [DA FORNIRE: che cosa] e elencale nella
  sezione 6.
"""


class Annullato(BaseException):
    """Interruzione chiesta dall'utente. BaseException e non Exception: deve
    attraversare i passi «prudenti» della regia, che trattengono gli errori."""


class ErroreRapporto(Exception):
    pass


# ---------- metodologia e richiesta ----------

def metodologie() -> list[dict]:
    """Le metodologie integrate (quelle dell'utente le elenca `Rapporti.metodologie`)."""
    return [{"id": d["id"], "nome": d["nome"]} for d in D.integrate().values()]


def _leggi_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def carica_metodologia(mid: str) -> tuple[dict, str]:
    if not re.fullmatch(r"[a-z0-9-]+", mid or "") or not (METODOLOGIE / f"{mid}.json").is_file():
        raise ErroreRapporto(f"metodologia sconosciuta: {mid}")
    m = _leggi_json(METODOLOGIE / f"{mid}.json")
    return m, (METODOLOGIE / m["estratto"]).read_text(encoding="utf-8")


def _una_riga(testo: str, massimo: int) -> str:
    return re.sub(r"\s+", " ", testo or "").strip()[:massimo]


def richiesta(sistema: str, ambito: str) -> str:
    """La richiesta del banco A con sistema e ambito dell'utente. I titoli «## »
    dentro l'ambito si neutralizzano: la regia conta esattamente sei sezioni."""
    sistema, ambito = _una_riga(sistema, 200), _una_riga(ambito, 4000)
    if not sistema or not ambito:
        raise ErroreRapporto("servono il nome del sistema e l'ambito della valutazione")
    return RICHIESTA.format(sistema=sistema, ambito=ambito)


# ---------- documenti → pagine ----------

def nome_sicuro(nome: str) -> str:
    """Solo il nome del file, con caratteri sicuri. L'estensione si controlla prima di
    accorciare, e si accorcia solo la parte prima dell'estensione: «a…a.pdf.exe» non
    deve diventare «a…a.pdf» (rilievo di Gemini del 4/12)."""
    base = Path((nome or "").replace("\\", "/")).name
    base = re.sub(r"[^\w.\- ]", "_", base).strip(" .")
    suffisso = Path(base).suffix.lower()
    radice = base[: len(base) - len(suffisso)].strip(" .")[:120]
    if not radice or suffisso not in ESTENSIONI:
        raise ErroreRapporto(f"tipo di file non supportato: {nome!r} (ammessi: {', '.join(ESTENSIONI)})")
    return radice + suffisso


def _testo_semplice(dati: bytes) -> str:
    for codifica in ("utf-8-sig", "cp1252"):
        try:
            return dati.decode(codifica)
        except UnicodeDecodeError:
            continue
    return dati.decode("latin-1")


_SCRIPT_DOCLING = """
import sys
from docling.document_converter import DocumentConverter
r = DocumentConverter().convert(sys.argv[1])
sys.stdout.buffer.write(r.document.export_to_markdown().encode("utf-8"))
"""


def _con_docling(percorso: Path, annulla: threading.Event | None = None, timeout: float = 1800) -> str | None:
    """docling in un processo a parte: la memoria dei suoi modelli si libera alla
    fine, e HF_HUB_OFFLINE impedisce che scarichi qualcosa (solo locale). None se
    docling non è installato. Annullare il rapporto ferma anche la conversione."""
    try:
        import importlib.util
        if importlib.util.find_spec("docling") is None:
            return None
    except (ImportError, ValueError):
        return None
    env = os.environ | {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "PYTHONIOENCODING": "utf-8"}
    return _esegui_annullabile([sys.executable, "-c", _SCRIPT_DOCLING, str(percorso)], env, annulla, timeout,
                               f"docling non ha convertito {percorso.name}")


def _esegui_annullabile(comando, env, annulla, timeout, cosa) -> str:
    """Un processo con l'uscita su file temporanei (niente stalli sui pipe pieni),
    controllato ogni mezzo secondo: si ferma se l'utente annulla o al timeout."""
    import tempfile
    with tempfile.TemporaryFile() as uscita, tempfile.TemporaryFile() as errori:
        p = subprocess.Popen(comando, stdout=uscita, stderr=errori, env=env)
        fine = time.monotonic() + timeout
        try:
            while p.poll() is None:
                if annulla is not None and annulla.is_set():
                    raise Annullato()
                if time.monotonic() > fine:
                    raise ErroreRapporto(f"{cosa}: oltre {int(timeout)} s")
                time.sleep(0.5)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
        uscita.seek(0)
        errori.seek(0)
        if p.returncode != 0:
            coda = errori.read().decode("utf-8", "replace").strip().splitlines()[-3:]
            raise ErroreRapporto(f"{cosa}: {' / '.join(coda)[:400]}")
        return uscita.read().decode("utf-8", "replace")


def _unisci_righe(testo: str) -> str:
    """Testo estratto da un PDF: le righe di un paragrafo vanno unite, altrimenti
    una frase spezzata a capo non si ritrova come citazione letterale."""
    paragrafi = re.split(r"\n\s*\n", testo)
    out = []
    for p in paragrafi:
        p = re.sub(r"-\n(?=[a-zà-ù])", "", p)          # parola spezzata col trattino
        out.append(re.sub(r"\s*\n\s*", " ", p).strip())
    return "\n\n".join(x for x in out if x)


def _con_pypdf(percorso: Path) -> str:
    """Come gli allegati: anche i PDF cifrati con la password utente vuota, e messaggi chiari altrimenti."""
    import pypdf
    from ... import allegati
    try:
        pagine = allegati.pagine_pypdf(pypdf, percorso.name, percorso.read_bytes())
    except allegati.ErroreAllegato as e:
        raise ErroreRapporto(f"{percorso.name}: {e}") from None
    return "\n\n".join(x for x in map(_unisci_righe, pagine) if x)


def _con_python_docx(percorso: Path) -> str:
    import docx
    righe = []
    documento = docx.Document(str(percorso))
    for par in documento.paragraphs:
        t = par.text.strip()
        if not t:
            continue
        stile = (par.style.name or "").lower() if par.style is not None else ""
        livello = re.search(r"(?:heading|titolo)\s*(\d)", stile)
        righe.append(f"{'#' * min(int(livello.group(1)) + 1, 6)} {t}" if livello else t)
    # Le tabelle in coda, una cella per riga: senza docling l'ordine nel documento si perde,
    # ma il testo no (rilievo di Gemini del 4/12).
    for tabella in documento.tables:
        for riga in tabella.rows:
            celle = [c.text.strip() for c in riga.cells if c.text.strip()]
            righe += list(dict.fromkeys(celle))     # le celle unite si ripetono
    return "\n\n".join(righe)


_RE_FIGURA_NEL_TESTO = re.compile(r"\[Figura\s+(IMG\d+)\b", re.IGNORECASE)


def rileva_figure_documento(percorso: Path, testo_estratto: str = "") -> dict:
    """Rilevamento deterministico delle figure (.docx/.pdf) e degli eventuali estratti visivi [Figura IMG#]."""
    est = percorso.suffix.lower()
    dati = percorso.read_bytes()
    info = {
        "figure_rilevate": 0,
        "pagine_con_figure": [],
        "pagine_scansionate": [],
        "avvisi": [],
    }
    if est == ".docx":
        ris = FD.rileva_figure_docx(percorso.name, dati)
        info["figure_rilevate"] = int(ris.get("figure_rilevate") or 0)
        info["avvisi"] = [f"{percorso.name}: {a}" for a in (ris.get("avvisi") or [])]
    elif est == ".pdf":
        ris = FD.rileva_figure_pdf(percorso.name, dati)
        info["figure_rilevate"] = int(ris.get("figure_rilevate") or 0)
        info["pagine_con_figure"] = list(ris.get("pagine_con_figure") or [])
        info["pagine_scansionate"] = list(ris.get("pagine_scansionate") or [])
        info["avvisi"] = [f"{percorso.name}: {a}" for a in (ris.get("avvisi") or [])]
    img_ids = list(dict.fromkeys(m.group(1).upper() for m in _RE_FIGURA_NEL_TESTO.finditer(testo_estratto or "")))
    return {
        "file": percorso.name,
        "figure_rilevate": max(info["figure_rilevate"], len(img_ids)),
        "pagine_con_figure": info["pagine_con_figure"],
        "pagine_scansionate": info["pagine_scansionate"],
        "figure_analizzate": len(img_ids),
        "estratti_visivi": img_ids,
        "da_verificare_visivo": bool(img_ids),
        "avvisi": info["avvisi"],
    }


def in_markdown(
    percorso: Path,
    annulla: threading.Event | None = None,
    *,
    includi_struttura: bool = False,
) -> tuple[str, str]:
    """(testo Markdown, come è stato convertito). Con `includi_struttura=True` usa l'estrazione
    strutturata Tappa 2A preservando `[Tabella T#]` e blocchi atomici."""
    est = percorso.suffix.lower()
    dati = percorso.read_bytes()
    if est in (".md", ".markdown", ".txt"):
        return _testo_semplice(dati), "testo"
    if est == ".csv":
        if includi_struttura:
            try:
                estr = AL.estrai_allegato(
                    percorso.name,
                    dati,
                    max_caratteri=None,
                    max_byte_testo=MAX_BYTE_FILE,
                    max_byte_documento=MAX_BYTE_FILE,
                    includi_struttura=True,
                )
            except AL.ErroreAllegato as e:
                raise ErroreRapporto(f"{percorso.name}: {e}") from None
            return estr["testo"], "csv-strutturato"
        return _testo_semplice(dati), "testo"
    if est == ".xlsx":
        try:
            estr = AL.estrai_allegato(
                percorso.name,
                dati,
                max_caratteri=None,
                max_byte_testo=MAX_BYTE_FILE,
                max_byte_documento=MAX_BYTE_FILE,
                includi_struttura=True,
            )
        except AL.ErroreAllegato as e:
            raise ErroreRapporto(f"{percorso.name}: {e}") from None
        return estr["testo"], "xlsx-strutturato"
    if includi_struttura and est in (".pdf", ".docx"):
        try:
            estr = AL.estrai_allegato(
                percorso.name,
                dati,
                max_caratteri=None,
                max_byte_testo=MAX_BYTE_FILE,
                max_byte_documento=MAX_BYTE_FILE,
                numera_pagine=True,
                includi_struttura=True,
            )
        except AL.ErroreAllegato as e:
            raise ErroreRapporto(f"{percorso.name}: {e}") from None
        return estr["testo"], "docx-strutturato" if est == ".docx" else "pdf-strutturato"
    md = _con_docling(percorso, annulla)
    if md is not None:
        return md, "docling"
    try:
        if est == ".pdf":
            return _con_pypdf(percorso), "pypdf (senza struttura dei titoli)"
        return _con_python_docx(percorso), "python-docx"
    except ImportError:
        raise ErroreRapporto(f"{percorso.name}: per i file Word serve il pacchetto facoltativo python-docx "
                             "(pip install python-docx), oppure carica il testo come .md o .txt")


_TITOLO = re.compile(r"^#{1,6}\s+\S", re.M)


_RECINTO = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")


def _sezioni(testo: str) -> list[str]:
    """Taglia ai titoli Markdown, fuori dai blocchi di codice. Un blocco si chiude
    solo con un recinto dello stesso carattere, lungo almeno quanto l'apertura e
    senza altro testo (CommonMark); «```codice```» su una riga non apre niente."""
    tagli, aperto, pos = [0], None, 0
    for riga in testo.splitlines(keepends=True):
        m = _RECINTO.match(riga.rstrip("\n"))
        if m:
            segno, resto = m.group(1), m.group(2)
            if aperto is None and not (segno[0] == "`" and "`" in resto):
                aperto = segno
            elif aperto and segno[0] == aperto[0] and len(segno) >= len(aperto) and not resto.strip():
                aperto = None
        elif aperto is None and _TITOLO.match(riga) and pos:
            tagli.append(pos)
        pos += len(riga)
    tagli.append(len(testo))
    return [testo[a:b] for a, b in zip(tagli, tagli[1:]) if testo[a:b].strip()]


def _taglio(testo: str, massimo: int) -> int:
    """Dove tagliare un paragrafo più lungo del tetto: a fine frase, altrimenti a fine
    riga o fra due parole, così che una frase citabile non resti spezzata."""
    finestra = testo[:massimo]
    for schema in (r"[.!?]\s", r"\n", r"\s"):
        tagli = [m.end() for m in re.finditer(schema, finestra)]
        if tagli and tagli[-1] > massimo // 2:
            return tagli[-1]
    return massimo


def _spezza(sezione: str, massimo: int) -> list[str]:
    """Una sezione troppo lunga si spezza ai paragrafi (e un paragrafo enorme a fine frase)."""
    if len(sezione) <= massimo:
        return [sezione]
    pezzi, corrente = [], ""
    for par in re.split(r"(?<=\n)(?=[ \t]*\n)", sezione):
        while len(par) > massimo:
            if corrente.strip():
                pezzi.append(corrente)
            corrente = ""
            t = _taglio(par, massimo)
            pezzi.append(par[:t])
            par = par[t:]
        if len(corrente) + len(par) > massimo:
            if corrente.strip():
                pezzi.append(corrente)
            corrente = ""
        corrente += par
    if corrente.strip():
        pezzi.append(corrente)
    return pezzi


def in_pagine(nome: str, testo: str, massimo: int = MAX_CARATTERI_PAGINA) -> dict[str, str]:
    """{nome della pagina: testo}. Un file corto resta una pagina sola, col suo nome."""
    testo = testo.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not testo:
        return {}
    if len(testo) <= massimo:
        return {nome: testo}
    pagine, corrente = [], ""
    for sez in _sezioni(testo):
        for pezzo in _spezza(sez, massimo):
            if corrente and len(corrente) + len(pezzo) > massimo:
                if corrente.strip():
                    pagine.append(corrente)
                corrente = ""
            corrente += pezzo
    if corrente.strip():
        pagine.append(corrente)
    n = len(pagine)
    return {f"{nome} (parte {i} di {n})": p.strip() for i, p in enumerate(pagine, 1)}


# ---------- il modello locale per la regia ----------

def chiamante(motore: Motore, modello: str, annulla: threading.Event, *, finestra: int = FINESTRA,
              max_token: int = MAX_TOKEN, timeout: float = TIMEOUT_CHIAMATA, stream=chat_stream, registra=None,
              temperatura: float = 0.2, logprobs: bool = False, usa_schema_json: bool = False):
    """La funzione `chiama(sistema, utente, schema=None)` che la regia si aspetta.

    I guasti del server diventano RuntimeError, che la regia trasforma in un
    passo fallito invece di perdere il rapporto. Un prompt troncato dalla
    finestra è un guasto, non una risposta: con Ollama si controlla anche che
    token letti + scritti restino sotto num_ctx (banco B, modelli.py).

    `temperatura`: 0,2 per le regie (invariata dal banco A); la bozza di metodologia usa 0.

    `registra(chiudi)` riceve la funzione che chiude la connessione in corso (None
    a chiamata finita): annullare la usa per interrompere anche la lettura del prompt,
    quando il server non manda nulla per decine di secondi (rilievo di Gemini del 4/12).
    Chiudere il client httpx da un altro thread NON sblocca una lettura già in corso
    (misurato il 4/12 sul Mac: dopo client.close() il thread restava fermo in recv);
    shutdown() sul socket sì, e il server, vista la connessione chiusa, smette di generare.

    Socket e chiusura li gestisce motori.Scaricamento: se l'annullamento arriva prima che la
    connessione TCP sia completa, il socket si chiude appena nasce (prima la lista locale delle
    prese era vuota in quel momento e la chiamata restava aperta fino alla risposta)."""
    registra = registra or (lambda chiudi: None)

    def chiama(sistema, utente, schema=None):
        if annulla.is_set():
            raise Annullato()
        inizio = time.monotonic()
        messaggi = [{"role": "system", "content": sistema}, {"role": "user", "content": utente}]
        parti, fine = [], {}
        client = _client_locale(httpx.Timeout(timeout, connect=5))
        # shutdown() + close() del socket (Scaricamento._chiudi): shutdown sblocca la recv su macOS
        # e Linux, close() su Windows (misurato il 4/12 sul PC, Python 3.14.5).
        controllo = Scaricamento()
        usa_completa = usa_schema_json and stream is chat_stream
        eventi = None
        if not usa_completa:
            extra_kw = {"schema_json": schema, "logprobs": logprobs} if (usa_schema_json or logprobs) else {}
            eventi = stream(motore, modello, messaggi, temperatura=temperatura, max_token=max_token, client=client,
                            tetto_finestra=finestra, finestra=finestra, schema=schema, timeout=timeout,
                            traccia=controllo.traccia, **extra_kw)
        registra(controllo.annulla)
        if annulla.is_set():
            controllo.annulla()     # annullato fra il controllo iniziale e registra(): si chiude da qui
        try:
            if usa_completa:
                testo_c, fine = M.chat_completa(
                    motore,
                    modello,
                    messaggi,
                    temperatura=temperatura,
                    max_token=max_token,
                    client=client,
                    tetto_finestra=finestra,
                    finestra=finestra,
                    schema_json=schema,
                    logprobs=logprobs,
                    timeout=timeout,
                    traccia=controllo.traccia,
                )
                if annulla.is_set():
                    raise Annullato()
                parti.append(testo_c)
            else:
                for ev in eventi:
                    if annulla.is_set():
                        raise Annullato()
                    if ev["tipo"] == "testo":
                        parti.append(ev["testo"])
                    else:
                        fine = ev
        except Annullato:
            raise
        except Exception as e:
            if annulla.is_set():        # la connessione l'ha chiusa l'annullamento
                raise Annullato() from e
            if isinstance(e, (httpx.HTTPError, json.JSONDecodeError)):
                raise RuntimeError(f"server del modello: {type(e).__name__}: {e}") from e
            raise
        finally:
            registra(None)
            if eventi is not None:
                eventi.close()      # chiude la connessione: il server smette di generare
            client.close()
        motivo = fine.get("motivo")
        letti, scritti = fine.get("token_letti") or 0, fine.get("token_generati") or 0
        if motivo == "interrotta" or not fine:
            raise RuntimeError("il server ha chiuso il flusso prima della fine della risposta")
        minimi = token_minimi(messaggi, MAX_CARATTERI_PER_TOKEN_GRC)
        if letti and letti < minimi:
            raise RuntimeError(f"prompt troncato: letti {letti} token, il minimo possibile è {minimi}")
        if motore.tipo == "ollama" and letti + scritti >= finestra:
            raise RuntimeError(f"Ollama: {letti} token letti + {scritti} scritti ≥ num_ctx {finestra}: "
                               "prompt o risposta probabilmente troncati")
        esito = {"testo": "".join(parti), "fine": motivo, "token_in": letti or None, "token_out": scritti or None,
                 "schema_imposto": bool(schema), "secondi": round(time.monotonic() - inizio, 2)}
        if usa_schema_json or logprobs or "schema_fallback" in fine or "confidenza" in fine:
            esito["schema_fallback"] = bool(fine.get("schema_fallback", False))
            esito["schema_vincolato"] = bool(schema) and not esito["schema_fallback"]
            if isinstance(fine.get("confidenza"), dict):
                esito["confidenza"] = fine["confidenza"]
            if fine.get("avvisi"):
                esito["avvisi"] = list(fine["avvisi"])
        return esito
    return chiama


# ---------- lavori ----------

def _intestazione(info: dict, lavoro: "Lavoro") -> str:
    if info.get("braccio") == "revisione-bozza":
        return _intestazione_revisione(info, lavoro)
    d = info.get("diario") or {}
    pagine = d.get("pagine") or {}
    sp = info.get("speso") or {}
    stato = info.get("stato", "?")
    # «verificato» della regia vuol dire: nessuna riga persa e ogni controllo eseguito.
    # Non vuol dire senza errori (prova del 4/12 su a001: stato «verificato», 7/8 criteri
    # del banco A, una frase C2 sul CRC): il titolo non deve promettere di più.
    titolo = "Rapporto completo" if stato == "verificato" else "Rapporto parziale"
    righe = [f"**{titolo}** — {lavoro.metodologia_nome}, sistema «{lavoro.sistema}», "
             f"modello `{lavoro.modello}`. {sp.get('chiamate', '?')} chiamate in "
             f"{round((sp.get('secondi') or 0) / 60, 1)} min."]
    if stato != "verificato":
        righe.append("")
        righe.append("> ⚠ Alcuni controlli non sono riusciti o mancano righe. Motivi:")
        for m in info.get("motivi_parziale") or []:
            righe.append(f"> - {m}")
    escluse = pagine.get("escluse") or []
    if escluse:
        righe += ["", f"> ⚠ {len(escluse)} pagine su {len(escluse) + len(pagine.get('scelte') or [])} non "
                      f"sono entrate nel contesto del modello (tetto di {pagine.get('tetto_pagine_token')} token): "
                      + ", ".join(escluse[:12]) + ("…" if len(escluse) > 12 else "")]
    convertiti = {n: c for n, c in lavoro.conversioni.items() if c != "testo"}
    if convertiti:
        righe += ["", "Documenti convertiti: " + "; ".join(f"{n} ({c})" for n, c in convertiti.items())]
    avvisi_fig = (lavoro.figure_info or {}).get("avvisi") or []
    if avvisi_fig:
        righe.append("")
        for av in avvisi_fig:
            righe.append(f"> ⚠ {av}")
    if info.get("braccio") == "regia-fasi":
        senza = not D.con_matrice(lavoro.definizione or {})
        nota = ("Il documento è stato scritto fase per fase. Le citazioni [fonte: …] sono frasi letterali dei tuoi "
                "documenti, inserite dal programma; "
                + ("identificativi, collegamenti fra le fasi e stati delle verifiche li ha assegnati e controllati il "
                   "programma" if senza else
                   "identificativi, collegamenti fra le fasi e livelli di rischio li ha assegnati, controllati e "
                   "calcolati il programma")
                + (", e ogni fase ha consultato il documento di riferimento della metodologia" if info.get("riferimento")
                   else "") + ". È una bozza da rivedere, non un documento approvato.")
    else:
        nota = ("Le citazioni [fonte: …] sono frasi letterali dei tuoi documenti, inserite dal programma e non "
                "copiate dal modello, e ogni controllo della regia è stato eseguito: le affermazioni che una protezione "
                "manca sono state ricontrollate contro le frasi più vicine. Restano possibili errori di giudizio "
                "(una frase su una protezione documentata in parte, un valore di scala discutibile): "
                "è una bozza da rivedere, non un rapporto approvato.")
    righe += ["", nota, "", "---", ""]
    return "\n".join(righe)


def _intestazione_revisione(info: dict, lavoro: "Lavoro") -> str:
    sp, rev = info.get("speso") or {}, info.get("revisione") or {}
    controlli = rev.get("controlli") or []
    rilievi = sum(len(s.get("rilievi") or []) for s in rev.get("sezioni") or [])
    ritirati = len(rev.get("rilievi_ritirati") or [])
    righe = [f"**Revisione della bozza** «{lavoro.bozza_file}» — {lavoro.metodologia_nome}, sistema «{lavoro.sistema}», "
             f"modello `{lavoro.modello}`. {sp.get('chiamate', '?')} chiamate in "
             f"{round((sp.get('secondi') or 0) / 60, 1)} min.", "",
             f"{len(controlli)} problemi dai controlli automatici, {rilievi} rilievi del modello sezione per sezione"
             + (f", {ritirati} {'ritirato' if ritirati == 1 else 'ritirati'} dal programma perché i documenti confermano "
                "la bozza." if ritirati else ".")]
    if info.get("stato") != "verificato":
        righe += ["", "> ⚠ Alcune sezioni non sono state riviste dal modello:"]
        righe += [f"> - {m}" for m in info.get("motivi_parziale") or []]
    avvisi_fig = (lavoro.figure_info or {}).get("avvisi") or []
    if avvisi_fig:
        righe.append("")
        for av in avvisi_fig:
            righe.append(f"> ⚠ {av}")
    cosa = ("valutazioni rispetto alla matrice" if D.con_matrice(lavoro.definizione or {})
            else "stati delle verifiche")
    righe += ["", f"I controlli automatici (sezioni, {cosa}, riferimenti) li ha fatti il "
                  "programma; ogni rilievo del modello cita le frasi dei documenti del prodotto, inserite alla lettera "
                  "dal programma. I rilievi restano suggerimenti da valutare. Il rapporto è anche nei file .md e .json "
                  "qui sotto.", "", "---", ""]
    return "\n".join(righe)


_FASI = (("ambito", "ambito ed esclusioni"), ("protezioni:", "protezioni documentate di"),
         ("eventi:", "eventi di minaccia per"), ("riga:", "valutazione di"), ("assenze:", "verifica delle assenze:"),
         ("confine:", "verifica del confine per"), ("sezione:", "sezione"), ("da_fornire", "informazioni da fornire"),
         ("fase:", "fase"), ("revisione:", "revisione della sezione"))
MODALITA = ("crea", "revisiona")
PAROLE_BOZZA = ("bozza", "draft")


def fase_leggibile(fase: str) -> str:
    """«riga:Jamming della radio» → «valutazione di Jamming della radio»."""
    for prefisso, nome in _FASI:
        if fase.startswith(prefisso):
            resto = fase[len(prefisso):].strip()
            return f"{nome} {resto}".strip() if prefisso.endswith(":") else nome
    return fase


def scegli_bozza(indicata: str, file: list[str]) -> str:
    """Il file della bozza fra quelli caricati: quello indicato (nome intero o senza estensione, maiuscole
    ignorate), altrimenti l'unico il cui nome contiene «bozza» o «draft». Servono anche i documenti del
    prodotto: la revisione si ancora a quelli, non alla bozza."""
    indicata = (indicata or "").strip().lower()
    if indicata:
        trovati = [n for n in file if n.lower() == indicata or Path(n).stem.lower() == Path(indicata).stem.lower()]
        trovati = trovati or [n for n in file if indicata in n.lower()]
        if len(trovati) != 1:
            raise ErroreRapporto(f"non trovo la bozza «{indicata}» fra i documenti caricati ({', '.join(file)}): "
                                 "scrivi il nome del file così come lo hai caricato")
    else:
        trovati = [n for n in file if any(p in n.lower() for p in PAROLE_BOZZA)]
        if len(trovati) != 1:
            raise ErroreRapporto("in «Revisiona bozza» indica quale documento è la tua bozza (campo «Bozza»), "
                                 "oppure mettile un nome che contiene «bozza»")
    if len(file) < 2:
        raise ErroreRapporto("carica, oltre alla bozza, almeno un documento del prodotto: la revisione cita quelli")
    return trovati[0]


def _serializza(o):
    return sorted(o) if isinstance(o, (set, frozenset)) else str(o)


class Lavoro:
    def __init__(self, cartella: Path, sistema: str, ambito: str, motore: Motore, modello: str,
                 conversazione: str, metodologia: str, definizione: dict | None = None, modalita: str = "crea",
                 bozza: str = ""):
        self.id = uuid.uuid4().hex
        self.modalita, self.bozza = modalita, bozza       # bozza: il nome indicato dall'utente (può essere vuoto)
        self.bozza_file = ""                               # il file della bozza, scelto all'avvio
        self.testo_bozza = ""
        self.cartella = cartella / self.id
        self.sistema, self.ambito = _una_riga(sistema, 200), ambito
        self.motore, self.modello, self.conversazione = motore, modello, conversazione
        self.metodologia = metodologia
        self.metodologia_nome = ""
        # Copia presa alla creazione: modificare o eliminare la metodologia dopo non cambia questo rapporto.
        self.definizione = definizione
        self.stato = "in_preparazione"     # → conversione → in_corso → completato | fallito | annullato
        self.fase, self.errore = "", ""
        self.file: dict[str, int] = {}
        self.conversioni: dict[str, str] = {}
        self.pagine: dict[str, str] = {}
        self.documenti_testo: dict[str, str] = {}
        self.figure_info: dict = {
            "figure_rilevate": 0,
            "figure_analizzate": 0,
            "estratti_visivi": [],
            "da_verificare_visivo": False,
            "avvisi": [],
            "dettagli": [],
        }
        self.risultato: dict | None = None
        self.annulla = threading.Event()
        self.regia = None
        self.chiudi = None              # chiude la chiamata al modello in corso
        self.inizio: float | None = None
        self.fine: float | None = None
        self.creato = adesso()

    def a_dict(self) -> dict:
        # Copie: il thread del lavoro aggiunge tracce e file mentre si legge.
        tracce = list(self.regia.tracce) if self.regia is not None else []
        ultima = tracce[-1]["fase"] if tracce else ""
        return {"id": self.id, "stato": self.stato, "fase": self.fase or fase_leggibile(ultima), "errore": self.errore,
                "sistema": self.sistema, "modello": self.modello, "conversazione": self.conversazione,
                "file": [{"nome": n, "byte": b} for n, b in list(self.file.items())],
                "pagine": len(self.pagine), "chiamate": len(tracce),
                "correzioni": sum(t.get("esito") == "errore" for t in tracce),
                "secondi": round(((self.fine or time.monotonic()) - self.inizio), 1) if self.inizio else 0,
                "esito": (self.risultato or {}).get("stato"), "modalita": self.modalita,
                "fasi": bool((self.definizione or {}).get("fasi")), "attese": self.attese()}

    def attese(self) -> int:
        """Chiamate attese, per la barra di avanzamento: una per fase o sezione con qualche correzione
        (stima), 80 per la Regia 2.1 (banco A: 46-93 misurate)."""
        d = self.definizione or {}
        if self.modalita == "revisiona":
            return max(4, round(len(D.titoli_attesi(d)) * 1.3)) if d else 8
        if d.get("fasi") and self.metodologia != D.PREDEFINITA:
            return max(4, round(len(d["fasi"]) * 1.3))
        return 80


class Rapporti:
    """I lavori in memoria; rapporti e diari su disco in <dati>/rapporti/<id>/."""

    def __init__(self, cartella: Path, archivio, regia=None, stream=chat_stream, regia_metodologia=None, *,
                 funzione_embedding=None, cache_embedding=None, modello_embed: str = "embed-locale"):
        self.cartella_dati = Path(cartella)
        self.cartella = Path(cartella) / "rapporti"
        self.archivio = archivio
        self.metodologie = D.Archivio(cartella)
        self._regia = regia            # per le prove: una classe compatibile con RegiaIntera (solo NIST)
        self._regia_metodologia = regia_metodologia     # per le prove: le altre metodologie
        self._stream = stream          # per le prove: un server di modelli finto
        self._funzione_embedding = funzione_embedding
        self._cache_embedding = cache_embedding
        self._modello_embed = modello_embed
        self.lavori: dict[str, Lavoro] = {}
        self._lock = threading.Lock()
        self.generatore = Generatore(
            stream,
            occupato=lambda: self._attivo() is not None,
            funzione_embedding=funzione_embedding,
            cache_embedding=cache_embedding,
            modello_embed=modello_embed,
        )

    def _attivo(self) -> Lavoro | None:
        return next((l for l in self.lavori.values() if l.stato in ("conversione", "in_corso")), None)

    def crea(self, sistema, ambito, motore, modello, conversazione, metodologia=D.PREDEFINITA, modalita="crea",
             bozza="") -> Lavoro:
        modalita = modalita or "crea"
        if modalita not in MODALITA:
            raise ErroreRapporto(f"modalità sconosciuta: {modalita} (ammesse: Crea documento, Revisiona bozza)")
        try:
            d = self.metodologie.leggi(metodologia)
        except D.ErroreDefinizione as e:
            raise ErroreRapporto(str(e)) from None
        bozza = _una_riga(bozza if isinstance(bozza, str) else "", 160)
        if modalita == "revisiona" and not _una_riga(ambito, 10):
            ambito = "revisione della bozza rispetto alla metodologia e ai documenti del prodotto"
        if d["id"] == D.PREDEFINITA:
            carica_metodologia(METODOLOGIA_BANCO)   # i dati della regia del banco ci sono
        richiesta(sistema, ambito)                  # valida subito, prima del caricamento dei file
        self.archivio.leggi(conversazione)          # KeyError se non esiste
        l = Lavoro(self.cartella, sistema, ambito, motore, modello, conversazione, d["id"], d, modalita, bozza)
        l.metodologia_nome = d["nome"]
        (l.cartella / "documenti").mkdir(parents=True, exist_ok=True)
        with self._lock:
            # I lavori mai avviati non si accumulano: ne resta uno per conversazione.
            for vecchio in [x for x in self.lavori.values()
                            if x.stato == "in_preparazione" and x.conversazione == conversazione]:
                self.lavori.pop(vecchio.id, None)
            self.lavori[l.id] = l
        return l

    def lavoro(self, lid: str) -> Lavoro:
        if lid not in self.lavori:
            raise KeyError(lid)
        return self.lavori[lid]

    def aggiungi_documento(self, lid: str, nome: str, dati: bytes) -> dict:
        nome = nome_sicuro(nome)
        if len(dati) > MAX_BYTE_FILE:
            raise ErroreRapporto(f"{nome}: più di {MAX_BYTE_FILE // 2**20} MB")
        if not dati:
            raise ErroreRapporto(f"{nome}: file vuoto")
        # Sotto il lock: un avvio o un altro caricamento in parallelo non devono vedere
        # metà dei controlli (rilievo di Gemini del 4/12).
        with self._lock:
            l = self.lavoro(lid)
            if l.stato != "in_preparazione":
                raise ErroreRapporto("il rapporto è già partito: non si aggiungono documenti")
            if len(l.file) >= MAX_FILE:
                raise ErroreRapporto(f"al massimo {MAX_FILE} file per rapporto")
            if sum(l.file.values()) + len(dati) > MAX_BYTE_TOTALI:
                raise ErroreRapporto(f"al massimo {MAX_BYTE_TOTALI // 2**20} MB in tutto")
            # Due file che diventano lo stesso nome sicuro non si sovrascrivono.
            radice, suffisso, n = nome[: -len(Path(nome).suffix)], Path(nome).suffix, 2
            while nome in l.file:
                nome, n = f"{radice}_{n}{suffisso}", n + 1
            (l.cartella / "documenti" / nome).write_bytes(dati)
            l.file[nome] = len(dati)
        return l.a_dict()

    def avvia(self, lid: str) -> dict:
        with self._lock:
            l = self.lavoro(lid)
            if l.stato != "in_preparazione":
                raise ErroreRapporto(f"rapporto già {l.stato}")
            if not l.file:
                raise ErroreRapporto("carica almeno un documento")
            attivo = self._attivo()
            if attivo is not None:
                raise ErroreRapporto("c'è già un rapporto in corso: aspetta che finisca o annullalo")
            if self.generatore.attiva() is not None:
                raise ErroreRapporto("il modello sta preparando una bozza di metodologia: aspetta che finisca")
            if l.modalita == "revisiona":
                l.bozza_file = scegli_bozza(l.bozza, list(l.file))
                altri = [n for n in l.file if n != l.bozza_file]
                intestazione = (f"Revisione della bozza «{l.bozza_file}» — {l.metodologia_nome} su «{l.sistema}»\n\n"
                                f"Ambito: {l.ambito}\n\nDocumenti del prodotto: " + ", ".join(altri))
            else:
                intestazione = (f"Rapporto — {l.metodologia_nome} su «{l.sistema}»\n\n"
                                f"Ambito: {l.ambito}\n\nDocumenti: " + ", ".join(l.file))
            # Il messaggio dell'utente prima di partire: la risposta non può arrivargli davanti.
            self.archivio.aggiungi(l.conversazione, "utente", intestazione,
                                   modo="rapporto", dettagli={"rapporto": l.id, "lavoro": l.id})
            l.stato, l.inizio = "conversione", time.monotonic()
        threading.Thread(target=self._esegui, args=(l,), daemon=True, name=f"rapporto-{l.id[:8]}").start()
        return l.a_dict()

    def _registra(self, l: "Lavoro", chiudi) -> None:
        """La chiusura della chiamata al modello in corso (None a chiamata finita). Sotto lo stesso
        lock di annulla(): o annulla() vede la chiusura nuova, o qui si vede l'annullamento già
        chiesto e si chiude subito. Nessuna connessione sfugge all'annullamento."""
        with self._lock:
            l.chiudi = chiudi
            gia_annullato = l.annulla.is_set()
        if gia_annullato and chiudi is not None:
            chiudi()

    def annulla(self, lid: str) -> dict:
        with self._lock:
            l = self.lavoro(lid)
            l.annulla.set()
            if l.stato == "in_preparazione":
                l.stato = "annullato"
            chiudi = l.chiudi
        if chiudi is not None:
            try:
                chiudi()
            except Exception:  # noqa: BLE001 — la connessione può essere già chiusa
                pass
        return l.a_dict()

    def testo(self, lid: str) -> str:
        """Anche dopo un riavvio dell'app: il rapporto resta su disco."""
        if not re.fullmatch(r"[0-9a-f]{32}", lid or ""):
            raise KeyError(lid)
        p = self.cartella / lid / "rapporto.md"
        if not p.is_file():
            raise ErroreRapporto("rapporto non ancora pronto")
        return p.read_text(encoding="utf-8")

    def nome_file(self, lid: str) -> str:
        revisione = re.fullmatch(r"[0-9a-f]{32}", lid or "") and (self.cartella / lid / "revisione.json").is_file()
        return f"{'revisione' if revisione else 'rapporto'}-{lid[:8]}.md"

    # ---------- esecuzione (nel thread) ----------

    def _converti(self, l: Lavoro) -> dict[str, str]:
        """Le pagine dei documenti del prodotto. In «revisiona» la bozza resta fuori (si cita il prodotto,
        non la bozza) e il suo testo va in `l.testo_bozza`."""
        usa_struttura = (l.modalita == "revisiona") or (l.metodologia != D.PREDEFINITA)
        pagine = {}
        tot_figure = 0
        tot_analizzate = 0
        estratti_visivi: list[str] = []
        avvisi_fig: list[str] = []
        dettagli_fig: list[dict] = []
        for nome in list(l.file):
            if l.annulla.is_set():
                raise Annullato()
            l.fase = f"conversione di {nome}"
            percorso = l.cartella / "documenti" / nome
            md, come = in_markdown(percorso, l.annulla, includi_struttura=usa_struttura)
            l.conversioni[nome] = come
            if nome == l.bozza_file:
                l.testo_bozza = md.replace("\r\n", "\n")
                continue
            md_norm = md.replace("\r\n", "\n")
            l.documenti_testo[nome] = md_norm
            if usa_struttura:
                finfo = rileva_figure_documento(percorso, md_norm)
                tot_figure += finfo["figure_rilevate"]
                tot_analizzate += finfo["figure_analizzate"]
                for img_id in finfo["estratti_visivi"]:
                    if img_id not in estratti_visivi:
                        estratti_visivi.append(img_id)
                for av in finfo["avvisi"]:
                    if av not in avvisi_fig:
                        avvisi_fig.append(av)
                if finfo["figure_rilevate"] or finfo["estratti_visivi"] or finfo["pagine_scansionate"]:
                    dettagli_fig.append(finfo)
            pagine |= in_pagine(nome, md)
        l.figure_info = {
            "figure_rilevate": tot_figure,
            "figure_analizzate": tot_analizzate,
            "estratti_visivi": estratti_visivi,
            "da_verificare_visivo": bool(estratti_visivi),
            "avvisi": avvisi_fig,
            "dettagli": dettagli_fig,
        }
        if not pagine:
            raise ErroreRapporto("i documenti non contengono testo leggibile")
        if l.modalita == "revisiona" and not l.testo_bozza.strip():
            raise ErroreRapporto(f"la bozza «{l.bozza_file}» non contiene testo leggibile")
        return pagine

    def _esegui(self, l: Lavoro):
        """Lo stato finale si pubblica solo dopo il salvataggio: chi legge «completato»
        trova già il rapporto su disco e nella conversazione (rilievo di Gemini del 4/12)."""
        info, testo = {}, ""
        finale = "fallito"

        def registra(chiudi):
            self._registra(l, chiudi)
        try:
            l.pagine = self._converti(l)
            if l.annulla.is_set():
                raise Annullato()
            riferimento = RF.carica(self.cartella_dati, l.metodologia) if l.metodologia not in D.RISERVATI else None
            if l.modalita == "revisiona" or (l.definizione.get("fasi") and l.metodologia != D.PREDEFINITA):
                from .regia_fasi import RegiaFasi, RevisoreBozza
                chiama = chiamante(
                    l.motore,
                    l.modello,
                    l.annulla,
                    stream=self._stream,
                    registra=registra,
                    logprobs=True,
                    usa_schema_json=True,
                )
                l.fase, l.stato = "", "in_corso"
                extra_fasi = {
                    "documenti_testo": l.documenti_testo,
                    "figure_info": l.figure_info,
                    "funzione_embedding": self._funzione_embedding,
                    "cache_embedding": self._cache_embedding,
                    "modello_embed": self._modello_embed,
                }
                if l.modalita == "revisiona":
                    l.regia = RevisoreBozza(chiama, l.pagine, l.bozza_file, l.testo_bozza, l.definizione, l.sistema,
                                            l.ambito, riferimento, budget={"secondi": SECONDI_REGIA}, **extra_fasi)
                else:
                    l.regia = RegiaFasi(chiama, l.pagine, l.definizione, l.sistema, l.ambito, riferimento,
                                        budget={"secondi": SECONDI_REGIA}, **extra_fasi)
                if not l.regia.frasi and not getattr(l.regia, "blocchi_disponibili", False):
                    raise ErroreRapporto("nei documenti non ci sono frasi citabili (testo vuoto o solo tabelle e codice)")
                testo, info = l.regia.esegui()
                l.risultato, finale = info, "completato"
                return
            chiama = chiamante(l.motore, l.modello, l.annulla, stream=self._stream, registra=registra)
            if l.metodologia == D.PREDEFINITA:
                # NIST: la regia del banco A con i suoi dati e la sua richiesta, invariate.
                metodologia, estratto = carica_metodologia(METODOLOGIA_BANCO)
                testo_richiesta = richiesta(l.sistema, l.ambito)
                if self._regia is None:
                    from regia.intera import RegiaIntera
                    classe = RegiaIntera
                else:
                    classe = self._regia
            else:
                metodologia, estratto = l.definizione, D.estratto(l.definizione)
                if riferimento:
                    # Senza fasi: i passaggi del documento di riferimento più vicini all'ambito, una volta
                    # nell'estratto (che va in ogni prompt della regia).
                    estratto += "\n\n" + RF.passaggi(
                        riferimento,
                        f"{l.ambito} {l.definizione['descrizione']}",
                        3000,
                        funzione_embedding=self._funzione_embedding,
                        cache_embedding=self._cache_embedding,
                        modello_embed=self._modello_embed,
                    )
                testo_richiesta = D.richiesta(l.definizione, l.sistema, l.ambito)
                if self._regia_metodologia is None:
                    from .regia_metodologia import RegiaMetodologia
                    classe = RegiaMetodologia
                else:
                    classe = self._regia_metodologia
            l.fase, l.stato = "", "in_corso"
            l.regia = classe(chiama, l.pagine, testo_richiesta, estratto, metodologia,
                             num_ctx=FINESTRA if l.motore.tipo == "ollama" else None,
                             budget={"secondi": SECONDI_REGIA})
            if not l.regia.frasi:
                raise ErroreRapporto("nei documenti non ci sono frasi citabili (testo vuoto o solo tabelle e codice)")
            testo, info = l.regia.esegui()
            l.risultato, finale = info, "completato"
        except Annullato:
            finale, l.errore = "annullato", "annullato dall'utente"
        except Exception as e:  # noqa: BLE001 — ErroreRegia, conversione, bug: va mostrato
            finale, l.errore = "fallito", f"{type(e).__name__}: {e}"
        finally:
            l.fine, l.fase = time.monotonic(), ""
            try:
                finale = self._salva(l, finale, testo, info)
            finally:
                l.stato = finale

    def _salva(self, l: Lavoro, stato: str, testo: str, info: dict) -> str:
        """Prima il rapporto (scrittura atomica), poi il messaggio, poi il diario: un
        guasto sul diario non deve far perdere il rapporto, e un rapporto non scritto
        non si dichiara completato (rilievo di Gemini del 4/12). Restituisce lo stato."""
        if l.regia is not None:
            info = info | {"speso": l.regia.speso()}
        messaggio, artefatti, avvisi = "", [], []
        if stato == "completato":
            corpo = _intestazione(info, l) + testo
            try:
                _scrivi_atomico(l.cartella / "rapporto.md", corpo)
                messaggio = corpo
                if info.get("revisione") is not None:
                    dati = json.dumps(info["revisione"] | {"speso": info.get("speso")}, ensure_ascii=False, indent=1)
                    _scrivi_atomico(l.cartella / "revisione.json", dati)
                    # Anche come file del messaggio (verice/artefatti.py): .md e .json scaricabili dalla pagina.
                    artefatti, avvisi = Artefatti(self.cartella_dati).salva(l.conversazione, [
                        {"nome": f"revisione-{l.id[:8]}.md", "contenuto": corpo},
                        {"nome": f"revisione-{l.id[:8]}.json", "contenuto": dati}])
                elif info.get("braccio") == "regia-fasi" and info.get("telemetria_ia") is not None:
                    dati_rap = json.dumps(
                        {
                            "formato": 1,
                            "tipo": "rapporto_fasi",
                            "metodologia": l.metodologia,
                            "sistema": l.sistema,
                            "stato": info.get("stato"),
                            "motivi_parziale": info.get("motivi_parziale") or [],
                            "fasi": info.get("fasi") or [],
                            "stato_compatto": info.get("stato_compatto") or {},
                            "telemetria_ia": info["telemetria_ia"],
                            "speso": info.get("speso"),
                        },
                        ensure_ascii=False,
                        indent=1,
                        default=_serializza,
                    )
                    _scrivi_atomico(l.cartella / "rapporto.json", dati_rap)
                for av_fig in (l.figure_info or {}).get("avvisi") or []:
                    if av_fig not in avvisi:
                        avvisi.append(av_fig)
            except (OSError, ValueError, KeyError) as e:
                stato, l.errore = "fallito", f"rapporto pronto ma non salvato su disco: {e}"
        elif stato == "annullato":
            messaggio = f"> Rapporto annullato dopo {l.a_dict()['chiamate']} chiamate al modello."
        try:
            self.archivio.aggiungi(l.conversazione, "assistente", messaggio, modo="rapporto", modello=l.modello,
                                   secondi=l.a_dict()["secondi"], avvisi=avvisi,
                                   **({"artefatti": artefatti} if artefatti else {}),
                                   dettagli={"rapporto": l.id, "lavoro": l.id, "stato": stato,
                                             "esito": (l.risultato or {}).get("stato")},
                                   errore=l.errore if stato == "fallito" else None)
        except KeyError:
            pass        # conversazione eliminata nel frattempo: il rapporto resta su disco
        except OSError as e:
            l.errore = (l.errore + " · " if l.errore else "") + f"messaggio non salvato nella conversazione: {e}"
        try:
            diario = {"id": l.id, "creato": l.creato, "stato": stato, "errore": l.errore,
                      "sistema": l.sistema, "ambito": l.ambito, "modello": l.modello, "motore": l.motore.url,
                      "metodologia": l.metodologia, "metodologia_definizione": l.definizione,
                      "modalita": l.modalita, "bozza": l.bozza_file,
                      "file": l.file, "conversioni": l.conversioni,
                      "figure": l.figure_info,
                      "pagine": {n: len(t) for n, t in l.pagine.items()},
                      "regia": dict(info), "tracce": l.regia.tracce if l.regia is not None else []}
            if isinstance(info.get("telemetria_ia"), dict):
                diario["telemetria_ia"] = info["telemetria_ia"]
            _scrivi_atomico(l.cartella / "diario.json",
                            json.dumps(diario, ensure_ascii=False, indent=1, default=_serializza))
        except (OSError, TypeError, ValueError) as e:
            l.errore = (l.errore + " · " if l.errore else "") + f"diario non salvato: {e}"
        return stato


def _scrivi_atomico(percorso: Path, testo: str):
    tmp = percorso.with_name(percorso.name + ".tmp")
    try:
        tmp.write_text(testo, encoding="utf-8")
        os.replace(tmp, percorso)
    finally:
        tmp.unlink(missing_ok=True)
