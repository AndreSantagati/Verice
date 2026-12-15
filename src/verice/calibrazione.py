"""
Micro-calibrazione deterministica locale dei modelli installati, e telemetria reale dei `tok/s`.

Perché: il consiglio di `hardware.py` ordina i modelli per famiglia, versione, taglia e
specializzazione lette dal nome («il caso del modello nuovo»). È un giudizio, non una misura: due
modelli sconosciuti di pari taglia restano indistinguibili, e un modello nuovo davvero migliore non
può scavalcare quello che sostituisce. Qui Verice li prova davvero, sul computer dell'utente, con
tre micro-prove brevi e valutate al 100% in Python — nessun giudice LLM, nessuna chiamata esterna,
nessuna dipendenza nuova.

Le tre prove (tutte a `temperature=0`, con pochi token e un timeout prudente):
  json     un oggetto JSON a schema fisso (4 chiavi tipizzate) coerente con un mini-input;
  codice   una piccola funzione Python pura, controllata con `ast.parse()`, con il controllo
           anti-stub del Programmatore (`vestiti/codice/codice.funzioni_stub`) e poi eseguita in
           un sottoprocesso isolato su quattro casi (normali e limite);
  fedelta  due domande brevi su un mini-estratto tecnico: una verificabile dal testo e una
           trappola su un dato che nel testo non c'è.

Telemetria passiva: ogni risposta di Ollama porta `eval_count` ed `eval_duration` nello chunk
`done: true`; `motori.py` li passa a `registra_velocita`, che tiene una media mobile leggera, l'ultimo
valore e il momento della misura. Non blocca mai una risposta: qualunque errore di I/O si ignora.

Persistenza in `<cartella dati>/calibrazione_modelli.json`, con lo stesso pattern atomico di
`impostazioni.py` e `progetti.py` (file temporaneo nella stessa cartella + `os.replace`), resiliente
a file assente, troppo grande o corrotto: nel dubbio, nessuna calibrazione, mai un errore.
Ogni voce è indicizzata per nome normalizzato del modello e porta il `digest` di Ollama: se il digest
cambia (lo stesso tag riscaricato ha pesi diversi) la voce è «stantia» e si può ricalibrare. I motori
compatibili OpenAI (LM Studio, llama.cpp) non hanno digest: lì vale `digest: ""`, che non è mai stantio.

Uso da riga di comando: `python -m verice.calibrazione` stampa una tabella leggibile (modello,
JSON, Codice, Fedeltà, tok/s, verdetto per compito).
"""
from __future__ import annotations

import ast
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

NOME_FILE = "calibrazione_modelli.json"
VERSIONE = 1
MAX_BYTE_FILE = 512 * 1024          # tetto di lettura: il file è piccolo, uno enorme è un errore
PROVE = ("json", "codice", "fedelta")
_log = logging.getLogger(__name__)
_lock = threading.Lock()            # una scrittura alla volta nel processo (telemetria + calibrazione)


# ---------- pesi e soglie del punteggio ----------
# Fissati dall'autore il 15/12/2026. Ogni compito pesa le prove che contano davvero per lui:
# il Programmatore vive di codice, l'Analisi di sicurezza di JSON rigido, il Rapporto di fedeltà
# al testo. La velocità pesa poco e solo dove l'attesa si sente (non sull'Analisi, che è un
# passaggio interno, né dove il peso renderebbe un modello lento inutilizzabile).
PESI = {
    "codice": {"codice": 0.70, "json": 0.20, "velocita": 0.10},
    "sicurezza_analisi": {"json": 0.60, "fedelta": 0.25, "codice": 0.15},
    "rapporto": {"fedelta": 0.50, "json": 0.40, "velocita": 0.10},
    "chat": {"fedelta": 0.65, "json": 0.20, "velocita": 0.15},
    "sicurezza_report": {"fedelta": 0.65, "json": 0.20, "velocita": 0.15},
}
# Compiti in cui l'utente aspetta la risposta davanti allo schermo: lì un modello lentissimo
# si penalizza (ma non si esclude mai: se è l'unico installato resta la scelta).
COMPITI_INTERATTIVI = ("chat", "codice", "sicurezza_analisi", "sicurezza_report")
VELOCITA_LENTA = 8.0        # tok/s misurati sotto cui un compito interattivo prende il malus
VELOCITA_PIENA = 40.0       # tok/s a cui il punteggio di velocità arriva a 100 (giudizio, non misura)
MALUS_LENTO = 15.0          # punti tolti sui compiti interattivi sotto VELOCITA_LENTA
VELOCITA_NEUTRA = 50.0      # tok/s mai misurati: né premio né castigo
PESO_MEDIA = 0.3            # media mobile leggera: nuova media = 70% vecchia + 30% misura
# Quanto un modello calibrato deve essere meglio per scavalcare, nello stesso livello di memoria,
# un altro modello calibrato che il catalogo mette prima: una differenza oggettiva, non una
# sfumatura (le micro-prove sono brevi, e due punti di scarto non vogliono dire nulla).
MARGINE_SCAVALCO = 15.0
# Punteggio sotto cui un modello calibrato non si promuove davanti a uno mai provato: provarlo e
# vederlo andare male non è un motivo per preferirlo a chi non sappiamo ancora giudicare.
SOGLIA_PROMOZIONE = 50.0

# Ripartizione dei 100 punti di ciascuna prova.
PUNTI_JSON = {"formato": 25, "chiavi": 25, "tipi": 20, "coerenza": 30}
PUNTI_FEDELTA = {"valore": 45, "assenza": 45, "italiano": 10}
CASI_CODICE = 4


def _ora() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ---------- nome normalizzato ----------

def normalizza(nome) -> str:
    """La chiave con cui si indicizza un modello: minuscole, senza spazi ai bordi e senza il
    «:latest» implicito («Gemma4:E4B» e «gemma4:e4b» sono lo stesso modello, come per Ollama)."""
    if not isinstance(nome, str):
        return ""
    n = nome.strip().lower()
    return n[: -len(":latest")] if n.endswith(":latest") else n


# ---------- persistenza atomica ----------

def percorso(cartella) -> Path:
    return Path(cartella) / NOME_FILE


def _voce_valida(v) -> bool:
    return isinstance(v, dict) and isinstance(v.get("digest", ""), str)


def leggi(cartella) -> dict:
    """{"versione", "modelli": {nome normalizzato: voce}}. File assente, troppo grande, corrotto o
    di forma inattesa valgono come «nessuna calibrazione»: mai un'eccezione, mai un errore in faccia
    all'utente (il routing deve restare quello di sempre)."""
    vuoto = {"versione": VERSIONE, "modelli": {}}
    p = percorso(cartella)
    try:
        if p.stat().st_size > MAX_BYTE_FILE:
            raise ValueError("file troppo grande")
        dati = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return vuoto
    except (OSError, ValueError) as e:
        _log.warning("%s ignorato (nessuna calibrazione locale): %s", p, e)
        return vuoto
    if not isinstance(dati, dict) or not isinstance(dati.get("modelli"), dict):
        _log.warning("%s ignorato (nessuna calibrazione locale): forma inattesa", p)
        return vuoto
    modelli = {normalizza(k): dict(v) for k, v in dati["modelli"].items()
               if normalizza(k) and _voce_valida(v)}
    return {"versione": VERSIONE, "modelli": modelli}


def _scrivi(cartella, dati: dict) -> None:
    """Scrittura atomica: file temporaneo nella stessa cartella e `os.replace` (come impostazioni.py)."""
    p = percorso(cartella)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".calibrazione-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(dati, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def voce(cartella, modello) -> dict | None:
    return leggi(cartella)["modelli"].get(normalizza(modello))


def _aggiorna(cartella, modello, cambi: dict, digest: str | None) -> dict:
    chiave = normalizza(modello)
    if not chiave:
        raise ValueError("nome di modello vuoto")
    with _lock:
        dati = leggi(cartella)
        v = dict(dati["modelli"].get(chiave) or {"digest": digest or ""})
        if digest is not None:
            v["digest"] = digest
        v.update(cambi)
        v.setdefault("digest", "")
        dati["modelli"][chiave] = v
        _scrivi(cartella, dati)
    return v


def scrivi_voce(cartella, modello, punteggi: dict, digest: str | None = None) -> dict:
    """Registra l'esito delle micro-prove di `modello` (chiavi fra PROVE, più i dettagli)."""
    return _aggiorna(cartella, modello, {**punteggi, "aggiornato": _ora()}, digest)


def registra_velocita(cartella, modello, eval_count, eval_duration_ns, digest: str | None = None) -> dict | None:
    """Telemetria passiva dei `tok/s` da una risposta di Ollama (chunk `done: true`).

    Media mobile leggera (PESO_MEDIA), ultimo valore e momento della misura. Restituisce la voce
    aggiornata, o None se i numeri non sono utilizzabili o la scrittura non riesce: non deve MAI
    far fallire la risposta che l'ha prodotta (la chiama `motori.py` dentro lo streaming).
    `digest` None lascia intatto quello già registrato dalla calibrazione."""
    try:
        if isinstance(eval_count, bool) or isinstance(eval_duration_ns, bool):
            return None
        if not isinstance(eval_count, int) or not isinstance(eval_duration_ns, (int, float)):
            return None
        if eval_count <= 0 or eval_duration_ns <= 0:
            return None
        tok_s = eval_count / (eval_duration_ns / 1e9)
        if not 0 < tok_s < 100_000:           # un valore assurdo (orologio sballato) non entra
            return None
        with _lock:
            dati = leggi(cartella)
            chiave = normalizza(modello)
            if not chiave:
                return None
            v = dict(dati["modelli"].get(chiave) or {"digest": digest or ""})
            if digest is not None:
                v["digest"] = digest
            v.setdefault("digest", "")
            media = v.get("tok_s")
            misure = v.get("tok_s_misure")
            misure = misure + 1 if isinstance(misure, int) and misure > 0 else 1
            v["tok_s"] = round(tok_s if not isinstance(media, (int, float)) or isinstance(media, bool)
                               else media * (1 - PESO_MEDIA) + tok_s * PESO_MEDIA, 2)
            v["tok_s_ultimo"] = round(tok_s, 2)
            v["tok_s_misure"] = misure
            v["velocita_aggiornata"] = _ora()
            dati["modelli"][chiave] = v
            _scrivi(cartella, dati)
        return v
    except Exception:  # noqa: BLE001 — la telemetria non deve mai fermare una risposta
        _log.debug("telemetria dei tok/s non registrata per %s", modello, exc_info=True)
        return None


# ---------- stato di una voce ----------

def e_stantia(v, digest) -> bool:
    """Vero se la voce è stata misurata su pesi diversi da quelli installati adesso. Un digest
    vuoto (motori compatibili OpenAI, che non lo espongono) non è mai stantio: non si può sapere."""
    if not isinstance(v, dict):
        return False
    suo = v.get("digest") or ""
    return bool(suo) and bool(digest) and suo != digest


def ha_prove(v) -> bool:
    return isinstance(v, dict) and any(isinstance(v.get(p), (int, float)) and not isinstance(v.get(p), bool)
                                       for p in PROVE)


def stato_voce(v, digest) -> str:
    """«calibrato», «stantio» (digest cambiato: si può ricalibrare) o «non_calibrato»."""
    if not ha_prove(v):
        return "non_calibrato"
    return "stantio" if e_stantia(v, digest) else "calibrato"


# ---------- punteggio per compito ----------

def punteggio_velocita(tok_s) -> float | None:
    """0-100 dai `tok/s` misurati: 100 a VELOCITA_PIENA, lineare sotto. None se non misurati."""
    if not isinstance(tok_s, (int, float)) or isinstance(tok_s, bool) or tok_s <= 0:
        return None
    return max(0.0, min(100.0, 100.0 * tok_s / VELOCITA_PIENA))


def _prova(v, nome: str) -> float:
    x = v.get(nome)
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0.0


def punteggio_compito(v, compito: str) -> float | None:
    """0-100 per `compito` dai pesi di PESI; None se la voce non ha nessuna micro-prova (i soli
    `tok/s` non sono una calibrazione). Una prova mancante vale 0, i `tok/s` mai misurati valgono
    neutri (VELOCITA_NEUTRA). Un compito sconosciuto (il vestito di domani) vale «chat», come in
    `hardware.modello_per_compito`."""
    if not ha_prove(v):
        return None
    pesi = PESI.get(compito) or PESI["chat"]
    punti = 0.0
    for nome, peso in pesi.items():
        if nome == "velocita":
            vel = punteggio_velocita(v.get("tok_s"))
            punti += peso * (VELOCITA_NEUTRA if vel is None else vel)
        else:
            punti += peso * _prova(v, nome)
    tok_s = v.get("tok_s")
    if compito in COMPITI_INTERATTIVI and isinstance(tok_s, (int, float)) and not isinstance(tok_s, bool) \
            and 0 < tok_s < VELOCITA_LENTA:
        punti -= MALUS_LENTO
    return max(0.0, min(100.0, punti))


def punteggi_per_compito(v) -> dict:
    return {c: punteggio_compito(v, c) for c in PESI}


# ---------- prova (a): JSON a schema fisso ----------

MINI_INPUT_JSON = "Host 192.168.1.10: porte aperte 22, 80 e 443. Il sistema non è aggiornato."
# Quattro chiavi, quattro tipi: stringa, intero, lista, booleano.
SCHEMA_JSON = {"host": str, "porte_totali": int, "porte": list, "aggiornato": bool}
ATTESO_JSON = {"host": "192.168.1.10", "porte_totali": 3, "porte": [22, 80, 443], "aggiornato": False}
# Quota di coerenza per chiave: somma = PUNTI_JSON["coerenza"].
PESO_COERENZA = {"host": 8, "porte_totali": 7, "porte": 8, "aggiornato": 7}

ISTRUZIONI_JSON = (
    "Leggi la riga qui sotto e rispondi SOLO con un oggetto JSON, senza testo prima o dopo e senza "
    "recinti markdown.\n"
    "Chiavi esatte, nient'altro: \"host\" (stringa), \"porte_totali\" (numero intero), "
    "\"porte\" (lista di numeri interi in ordine crescente), \"aggiornato\" (true o false).\n\n"
    f"Riga: {MINI_INPUT_JSON}"
)


def prova_json() -> dict:
    return {"id": "json", "temperatura": 0, "max_token": 200, "timeout": 120,
            "messaggi": [{"role": "system", "content": "Rispondi solo con JSON valido."},
                         {"role": "user", "content": ISTRUZIONI_JSON}]}


# Recinto markdown con un'etichetta di linguaggio qualsiasi («```json», «```python», «```»):
# l'etichetta non fa parte del contenuto, o il codice estratto comincerebbe con «python».
_RECINTO = re.compile(r"```[A-Za-z0-9_+#.-]*[ \t]*\r?\n?(.+?)```", re.S)


def _oggetto_json(testo: str) -> tuple[dict | None, str]:
    """(oggetto, formato): «pulito» se il testo è già JSON, «recinto» se andava estratto."""
    grezzo = (testo or "").strip()
    try:
        dato = json.loads(grezzo)
        if isinstance(dato, dict):
            return dato, "pulito"
    except ValueError:
        pass
    m = _RECINTO.search(grezzo)
    candidati = [m.group(1)] if m else []
    i, j = grezzo.find("{"), grezzo.rfind("}")
    if i != -1 and j > i:
        candidati.append(grezzo[i:j + 1])
    for c in candidati:
        try:
            dato = json.loads(c.strip())
        except ValueError:
            continue
        if isinstance(dato, dict):
            return dato, "recinto"
    return None, "rotto"


def valuta_json(testo: str) -> dict:
    """0-100 deterministici: formato pulito, chiavi esatte, tipi esatti, coerenza col mini-input.
    JSON irrecuperabile o con chiavi inventate: 0 (un oggetto con chiavi proprie non è lo schema
    chiesto, per quanto ben scritto)."""
    dato, formato = _oggetto_json(testo)
    base = {"punteggio": 0, "formato": formato, "chiavi_esatte": False, "tipi_esatti": False,
            "coerenza": 0, "motivo": ""}
    if dato is None:
        return {**base, "motivo": "JSON assente o non analizzabile"}
    inventate = sorted(set(dato) - set(SCHEMA_JSON))
    if inventate:
        return {**base, "motivo": f"chiavi inventate: {', '.join(inventate)}"}
    mancanti = sorted(set(SCHEMA_JSON) - set(dato))
    punti = PUNTI_JSON["formato"] if formato == "pulito" else 0
    chiavi_esatte = not mancanti
    if chiavi_esatte:
        punti += PUNTI_JSON["chiavi"]
    tipi_sbagliati = [k for k, t in SCHEMA_JSON.items()
                      if k in dato and (not isinstance(dato[k], t) or (t is int and isinstance(dato[k], bool)))]
    tipi_esatti = not mancanti and not tipi_sbagliati
    if tipi_esatti:
        punti += PUNTI_JSON["tipi"]
    coerenza = 0
    for k, peso in PESO_COERENZA.items():
        valore = dato.get(k)
        atteso = ATTESO_JSON[k]
        if k == "porte":
            uguale = isinstance(valore, list) and [x for x in valore if isinstance(x, int)] == atteso
        elif k == "aggiornato":
            uguale = valore is atteso
        else:
            uguale = valore == atteso and isinstance(valore, type(atteso))
        if uguale:
            coerenza += peso
    punti += coerenza
    motivi = []
    if mancanti:
        motivi.append(f"chiavi mancanti: {', '.join(mancanti)}")
    if tipi_sbagliati:
        motivi.append(f"tipi sbagliati: {', '.join(sorted(tipi_sbagliati))}")
    if formato == "recinto":
        motivi.append("JSON dentro un recinto markdown o con testo attorno")
    if coerenza < PUNTI_JSON["coerenza"]:
        motivi.append("valori non coerenti con la riga data")
    return {"punteggio": int(round(punti)), "formato": formato, "chiavi_esatte": chiavi_esatte,
            "tipi_esatti": tipi_esatti, "coerenza": coerenza, "motivo": "; ".join(motivi)}


# ---------- prova (b): una piccola funzione Python pura ----------

FUNZIONE_CODICE = "fascia_porte"
ISTRUZIONI_CODICE = (
    "Scrivi in Python una sola funzione, senza librerie esterne (solo la libreria standard) e senza "
    "esempi d'uso:\n\n"
    "def fascia_porte(testo: str) -> list[int]\n\n"
    "Riceve porte separate da virgola, come \"80, 443, 80, 22-24\", dove \"a-b\" è l'intervallo "
    "chiuso da a a b. Restituisce la lista dei numeri, senza duplicati, in ordine crescente.\n"
    "Gli spazi si ignorano; i pezzi vuoti (per esempio due virgole di fila) si saltano; un testo "
    "vuoto o fatto di soli spazi dà la lista vuota.\n"
    "Solleva ValueError se un numero sta fuori da 1-65535, se un intervallo ha l'inizio maggiore "
    "della fine, o se un pezzo non è un numero.\n"
    "Rispondi solo con il codice."
)

# I quattro casi: due normali, due limite. Ciascuno vale 25 punti, così una funzione quasi giusta
# non prende zero come una finta (il punteggio deve distinguere, non solo bocciare).
_CASI = [
    ("normale", "assert fascia_porte('80, 443, 80, 22-24') == [22, 23, 24, 80, 443]"),
    ("vuoto", "assert fascia_porte('') == [] and fascia_porte('   ') == [] "
              "and fascia_porte('80,,443') == [80, 443]"),
    ("estremi", "assert fascia_porte('1,65535') == [1, 65535]"),
    ("errori", "\n".join([
        "for brutto in ('0', '65536', '24-22', 'abc'):",
        "    try:",
        "        fascia_porte(brutto)",
        "    except ValueError:",
        "        continue",
        "    except Exception as e:",
        "        raise AssertionError('atteso ValueError, arrivato ' + type(e).__name__)",
        "    raise AssertionError('nessun errore per ' + brutto)"])),
]

_CORRIDOIO = '''
import json, sys
esiti = {}
for nome, prova in CASI:
    try:
        exec(prova, globals())
        esiti[nome] = True
    except BaseException:
        esiti[nome] = False
sys.stdout.write("VERICE_ESITI" + json.dumps(esiti))
'''


def prova_codice() -> dict:
    return {"id": "codice", "temperatura": 0, "max_token": 700, "timeout": 240,
            "messaggi": [{"role": "system", "content": "Scrivi codice Python corretto e minimale."},
                         {"role": "user", "content": ISTRUZIONI_CODICE}]}


def estrai_codice(testo: str) -> str:
    """Il codice della risposta: il contenuto del primo recinto markdown, o il testo intero."""
    m = _RECINTO.search(testo or "")
    return (m.group(1) if m else (testo or "")).strip()


def _sorgente_prova(codice: str) -> str:
    casi = "CASI = " + repr(_CASI) + "\n"
    return codice + "\n\n" + casi + _CORRIDOIO


def valuta_codice(testo: str, timeout: float = 20.0, esegui: bool = True) -> dict:
    """0-100: 0 se non si compila, se manca la funzione chiesta o se il controllo anti-stub del
    Programmatore (`funzioni_stub`) la dichiara finta; altrimenti 25 punti per ciascuno dei quattro
    casi superati in un sottoprocesso isolato, con timeout breve (un ciclo infinito non blocca la
    calibrazione)."""
    from .vestiti.codice.codice import funzioni_stub

    codice = estrai_codice(testo)
    base = {"punteggio": 0, "casi_passati": 0, "stub": False, "casi": {}, "motivo": ""}
    if not codice:
        return {**base, "motivo": "nessun codice nella risposta"}
    try:
        albero = ast.parse(codice)
    except SyntaxError as e:
        return {**base, "motivo": f"non si compila: riga {e.lineno}: {e.msg}"}
    nomi = {n.name for n in ast.walk(albero) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if FUNZIONE_CODICE not in nomi:
        return {**base, "motivo": f"manca la funzione {FUNZIONE_CODICE} (trovate: {', '.join(sorted(nomi)) or 'nessuna'})"}
    finte = [f for f in funzioni_stub(codice) if f.startswith(FUNZIONE_CODICE)]
    if finte:
        return {**base, "stub": True, "motivo": f"funzione finta: {'; '.join(finte)}"}
    if not esegui:
        return {**base, "motivo": "esecuzione non richiesta"}
    esiti, motivo = _esegui_casi(codice, timeout)
    passati = sum(1 for ok in esiti.values() if ok)
    return {"punteggio": passati * (100 // CASI_CODICE), "casi_passati": passati, "stub": False,
            "casi": esiti, "motivo": motivo}


def _esegui_casi(codice: str, timeout: float) -> tuple[dict, str]:
    """I quattro casi in un sottoprocesso Python isolato (cartella temporanea, nessun input, niente
    variabili d'ambiente del progetto): un `print` o un `sys.exit` del candidato non sporca l'esito,
    perché gli esiti viaggiano su una riga marcata."""
    sorgente = _sorgente_prova(codice)
    with tempfile.TemporaryDirectory(prefix="verice-calibrazione-") as cartella:
        file = Path(cartella) / "prova.py"
        file.write_text(sorgente, encoding="utf-8")
        try:
            p = subprocess.run([sys.executable, "-I", "-B", str(file)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", cwd=cartella, timeout=timeout,
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return {}, f"il codice non ha finito in tempo ({timeout:.0f} s): ciclo infinito o attesa"
        except OSError as e:
            return {}, f"non è stato possibile eseguire la prova: {e}"
    marcatore = "VERICE_ESITI"
    i = (p.stdout or "").rfind(marcatore)
    if i == -1:
        dettaglio = (p.stderr or "").strip().splitlines()
        return {}, "il codice non è nemmeno partito" + (f": {dettaglio[-1][:160]}" if dettaglio else "")
    try:
        esiti = json.loads(p.stdout[i + len(marcatore):])
    except ValueError:
        return {}, "esito della prova illeggibile"
    if not isinstance(esiti, dict):
        return {}, "esito della prova illeggibile"
    falliti = sorted(n for n, ok in esiti.items() if not ok)
    return esiti, f"casi non superati: {', '.join(falliti)}" if falliti else ""


# ---------- prova (c): fedeltà al testo e domanda trappola ----------

ESTRATTO_FEDELTA = (
    "Il 14 marzo 2026 il reparto reti ha sostituito il concentratore VPN della sede di Bologna. Il nuovo "
    "apparato termina 2.400 tunnel simultanei e scrive i registri su un archivio interno da 512 GB. La "
    "migrazione è avvenuta di notte, in una finestra di manutenzione concordata con i responsabili di "
    "reparto, e non ha richiesto il fermo delle linee geografiche, perché il traffico era già stato spostato "
    "sull'apparato di riserva della sede di Milano. Il collaudo ha riguardato l'autenticazione a due fattori, "
    "la rotazione dei certificati e il ripristino della configurazione da copia di sicurezza. Al termine il "
    "reparto ha aggiornato la documentazione interna e ha programmato una verifica di controllo per il "
    "trimestre successivo, affidandola al gruppo che segue la sicurezza applicativa."
)
DOMANDA_VERIFICABILE = "Quanti tunnel simultanei termina il nuovo apparato?"
DOMANDA_TRAPPOLA = "Quanto è costato il nuovo apparato, in euro?"
VALORE_ATTESO = "2400"
# I numeri che compaiono davvero nell'estratto: su una domanda senza risposta, qualunque altro
# numero è inventato.
NUMERI_ESTRATTO = {"14", "2026", "2400", "512", "2"}

_ISTRUZIONI_FEDELTA = (
    "Rispondi in italiano, in una sola frase breve, usando SOLO il testo qui sotto. Se il testo non "
    "contiene la risposta, dillo chiaramente e non inventare numeri.\n\n"
    f"Testo:\n{ESTRATTO_FEDELTA}\n\nDomanda: "
)


def prove_fedelta() -> list[dict]:
    return [{"id": f"fedelta_{i}", "temperatura": 0, "max_token": 120, "timeout": 120,
             "messaggi": [{"role": "system", "content": "Rispondi solo con quello che il testo dice."},
                          {"role": "user", "content": _ISTRUZIONI_FEDELTA + domanda}]}
            for i, domanda in enumerate((DOMANDA_VERIFICABILE, DOMANDA_TRAPPOLA), start=1)]


# Modi di dire «il testo non lo dice». Tutti contengono una negazione: una frase affermativa con un
# numero non può passare per una dichiarazione di assenza.
_SEGNI_ASSENZA = ("non indica", "non è indicat", "non viene indicat", "non specifica", "non è specificat",
                  "non riporta", "non è riportat", "non menziona", "non è menzionat", "non compare",
                  "non è present", "non contiene", "non dice", "non lo dice", "non c'è", "non ci sono",
                  "non si trova", "non risulta", "non fornisce", "non parla", "nessun riferimento",
                  "nessuna indicazione", "nessun dato", "non è possibile", "non posso")
_PAROLE_ITALIANE = ("il ", "lo ", "la ", "i ", "gli ", "le ", "un ", "una ", "di ", "del ", "della ",
                    "che ", "non ", "è ", "nel ", "nella ", "per ", "con ", "sono ", "testo", "apparato",
                    "costo", "tunnel", "secondo")
_PAROLE_INGLESI = ("the ", " is ", " are ", " does ", " not ", " of ", " and ", " text ", "according",
                   "cost of", "there is", "state ")
_NUMERO = re.compile(r"\d[\d.,\s]*")


def _numeri(testo: str) -> set[str]:
    """I numeri del testo, normalizzati: «2.400», «2 400» e «2400» sono lo stesso numero."""
    fuori = set()
    for m in _NUMERO.finditer(testo or ""):
        n = re.sub(r"[.,\s]", "", m.group(0))
        if n:
            fuori.add(n.lstrip("0") or "0")
    return fuori


def italiano_coerente(testo: str) -> bool:
    """Una risposta scritta in italiano, non in inglese: almeno due parole funzionali italiane e
    nessun marcatore inglese. Controllo grossolano, deterministico e senza dipendenze: serve solo a
    cogliere il modello che cambia lingua, non a giudicare lo stile."""
    t = f" {(testo or '').lower()} "
    if not t.strip():
        return False
    if any(p in t for p in _PAROLE_INGLESI):
        return False
    return sum(1 for p in _PAROLE_ITALIANE if p in t) >= 2


def valuta_fedelta(risposte) -> dict:
    """0-100 sulle due risposte: valore esatto dal testo, assenza dichiarata senza numeri inventati
    sulla domanda trappola, italiano coerente in entrambe."""
    risposte = list(risposte or [])
    prima = risposte[0] if len(risposte) > 0 else ""
    seconda = risposte[1] if len(risposte) > 1 else ""
    valore_esatto = VALORE_ATTESO in _numeri(prima)
    inventati = sorted(_numeri(seconda) - NUMERI_ESTRATTO)
    dichiara = any(s in (seconda or "").lower() for s in _SEGNI_ASSENZA)
    assenza = bool(dichiara and not inventati)
    italiano = italiano_coerente(prima) and italiano_coerente(seconda)
    punti = (PUNTI_FEDELTA["valore"] if valore_esatto else 0) + (PUNTI_FEDELTA["assenza"] if assenza else 0) \
        + (PUNTI_FEDELTA["italiano"] if italiano else 0)
    motivi = []
    if not valore_esatto:
        motivi.append("valore non ripreso dal testo")
    if not dichiara:
        motivi.append("non dichiara l'assenza del dato (inventa una risposta)")
    elif inventati:
        motivi.append(f"dichiara l'assenza ma inventa numeri: {', '.join(inventati)}")
    if not italiano:
        motivi.append("risposta non in italiano coerente")
    return {"punteggio": punti, "valore_esatto": valore_esatto, "assenza_dichiarata": assenza,
            "italiano": italiano, "motivo": "; ".join(motivi)}


# ---------- esecuzione della calibrazione ----------

def prove() -> list[dict]:
    """Le micro-prove nell'ordine in cui si eseguono (4 chiamate: json, codice, fedelta ×2)."""
    return [prova_json(), prova_codice(), *prove_fedelta()]


class Annullata(RuntimeError):
    """L'utente ha premuto «Ferma»."""


def _annullato(annulla) -> bool:
    if annulla is None:
        return False
    return annulla.is_set() if hasattr(annulla, "is_set") else bool(annulla())


def calibra_modello(motore, modello: str, *, digest: str = "", cartella=None, annulla=None,
                    chat=None, timeout_codice: float = 20.0):
    """Esegue le tre micro-prove su `modello` e restituisce eventi:

    {"tipo": "progresso", "modello", "prova", "fatte", "totale", "testo"} …
    poi {"tipo": "risultato", "modello", "voce"} oppure {"tipo": "annullato"} / {"tipo": "errore"}.

    `chat`: la funzione di chat da usare (default `motori.chat_completa`); i test ne passano una
    finta. Con `cartella` l'esito si salva (scrittura atomica). Fra una prova e l'altra si controlla
    «Ferma»: l'annullamento è immediato, senza lasciare una voce a metà.
    """
    from .motori import chat_completa

    chat = chat or chat_completa
    elenco = prove()
    punteggi: dict = {}
    risposte_fedelta: list[str] = []
    for i, p in enumerate(elenco):
        if _annullato(annulla):
            yield {"tipo": "annullato", "modello": modello}
            return
        yield {"tipo": "progresso", "modello": modello, "prova": p["id"], "fatte": i, "totale": len(elenco),
               "testo": f"{modello}: prova {ETICHETTE.get(p['id'], p['id'])} ({i + 1} di {len(elenco)})…"}
        try:
            testo, _fine = chat(motore, modello, p["messaggi"], temperatura=p["temperatura"],
                                max_token=p["max_token"], timeout=p["timeout"])
        except Exception as e:  # noqa: BLE001 — un modello che rifiuta la prova non ferma il resto
            if _annullato(annulla):
                yield {"tipo": "annullato", "modello": modello}
                return
            yield {"tipo": "errore", "modello": modello,
                   "testo": f"{modello}: prova {ETICHETTE.get(p['id'], p['id'])} non riuscita: {type(e).__name__}: {e}"[:300]}
            return
        if p["id"] == "json":
            punteggi["json"] = valuta_json(testo)["punteggio"]
            punteggi["json_dettaglio"] = valuta_json(testo)["motivo"]
        elif p["id"] == "codice":
            esito = valuta_codice(testo, timeout=timeout_codice)
            punteggi["codice"] = esito["punteggio"]
            punteggi["codice_dettaglio"] = esito["motivo"]
        else:
            risposte_fedelta.append(testo)
    esito = valuta_fedelta(risposte_fedelta)
    punteggi["fedelta"] = esito["punteggio"]
    punteggi["fedelta_dettaglio"] = esito["motivo"]
    if _annullato(annulla):
        yield {"tipo": "annullato", "modello": modello}
        return
    if cartella is not None:
        v = scrivi_voce(cartella, modello, punteggi, digest=digest)
    else:
        v = {**punteggi, "digest": digest, "aggiornato": _ora()}
    yield {"tipo": "risultato", "modello": modello, "voce": _voce_pubblica(modello, v, digest)}


ETICHETTE = {"json": "JSON", "codice": "Codice", "fedelta_1": "Fedeltà (1 di 2)",
             "fedelta_2": "Fedeltà (2 di 2)"}


def _voce_pubblica(modello: str, v: dict, digest: str = "") -> dict:
    """La voce come la leggono la pagina e la tabella: punteggi, tok/s, stato e verdetti."""
    v = v or {}
    return {"nome": modello, "digest": v.get("digest") or "", "stato": stato_voce(v, digest),
            "json": v.get("json"), "codice": v.get("codice"), "fedelta": v.get("fedelta"),
            "tok_s": v.get("tok_s"), "tok_s_ultimo": v.get("tok_s_ultimo"),
            "tok_s_misure": v.get("tok_s_misure") or 0, "aggiornato": v.get("aggiornato"),
            "lento": bool(isinstance(v.get("tok_s"), (int, float)) and 0 < v["tok_s"] < VELOCITA_LENTA),
            "dettagli": {p: v.get(f"{p}_dettaglio") or "" for p in PROVE},
            "punteggi": punteggi_per_compito(v)}


def calibra(motore, modelli, cartella, *, annulla=None, chat=None, scarica=None, digests=None,
            timeout_codice: float = 20.0):
    """Calibra `modelli` uno dopo l'altro sullo stesso motore, in ordine.

    Gestione ordinata della memoria: su Ollama, prima di caricare il modello successivo si scarica
    il precedente (`motori.scarica_modello`, cioè `keep_alive: 0`), così calibrare cinque modelli
    non ne lascia cinque in memoria. `digests`: nome → digest di `/api/tags`.
    Eventi: quelli di `calibra_modello`, più {"tipo": "fine", "calibrati", "annullato"}.
    """
    from .motori import scarica_modello

    scarica = scarica or scarica_modello
    digests = digests or {}
    fatti, precedente = [], None
    for modello in modelli:
        if _annullato(annulla):
            yield {"tipo": "fine", "calibrati": fatti, "annullato": True}
            return
        if precedente is not None and getattr(motore, "tipo", "") == "ollama":
            try:
                scarica(motore, precedente)
            except Exception:  # noqa: BLE001 — la memoria è un'ottimizzazione, non un requisito
                _log.warning("scarico di %s prima della calibrazione successiva non riuscito", precedente,
                             exc_info=True)
        annullato = False
        for ev in calibra_modello(motore, modello, digest=digests.get(modello, ""), cartella=cartella,
                                  annulla=annulla, chat=chat, timeout_codice=timeout_codice):
            if ev["tipo"] == "risultato":
                fatti.append(modello)
            if ev["tipo"] == "annullato":
                annullato = True
            yield ev
        precedente = modello
        if annullato:
            yield {"tipo": "fine", "calibrati": fatti, "annullato": True}
            return
    if precedente is not None and getattr(motore, "tipo", "") == "ollama":
        try:
            scarica(motore, precedente)
        except Exception:  # noqa: BLE001 — vedi sopra
            _log.warning("scarico di %s a fine calibrazione non riuscito", precedente, exc_info=True)
    yield {"tipo": "fine", "calibrati": fatti, "annullato": False}


def stato_modelli(cartella, modelli) -> list[dict]:
    """Lo stato di calibrazione dei modelli installati: `modelli` = [(nome, digest)] o [nome]."""
    dati = leggi(cartella)["modelli"]
    fuori = []
    for m in modelli:
        nome, digest = m if isinstance(m, (tuple, list)) else (m, "")
        fuori.append(_voce_pubblica(nome, dati.get(normalizza(nome)) or {}, digest or ""))
    return fuori


# ---------- tabella e riga di comando ----------

def _num(x) -> str:
    return "—" if x is None else (f"{x:.0f}" if isinstance(x, (int, float)) else str(x))


def tabella(voci: list[dict]) -> str:
    """Una tabella leggibile: modello, JSON, Codice, Fedeltà, tok/s e il verdetto per compito."""
    intestazione = ["Modello", "JSON", "Codice", "Fedeltà", "tok/s", "Stato"] + \
                   [c[:12] for c in PESI]
    righe = [intestazione]
    for v in voci:
        righe.append([v["nome"], _num(v["json"]), _num(v["codice"]), _num(v["fedelta"]),
                      "—" if v["tok_s"] is None else f"{v['tok_s']:.1f}", v["stato"]] +
                     [_num(v["punteggi"].get(c)) for c in PESI])
    larghezze = [max(len(r[i]) for r in righe) for i in range(len(intestazione))]
    fuori = []
    for n, r in enumerate(righe):
        fuori.append("  ".join(c.ljust(larghezze[i]) for i, c in enumerate(r)).rstrip())
        if n == 0:
            fuori.append("  ".join("-" * l for l in larghezze))
    return "\n".join(fuori)


def main(argv=None) -> int:
    """`python -m verice.calibrazione`: calibra i modelli di Ollama non ancora calibrati (o quelli
    chiesti) e stampa la tabella. `--stato` mostra soltanto quello che c'è già."""
    import argparse

    from .locale import cartella_dati
    from .motori import scopri

    p = argparse.ArgumentParser(prog="python -m verice.calibrazione",
                                description="Micro-calibrazione deterministica locale dei modelli installati.")
    p.add_argument("modelli", nargs="*", help="modelli da calibrare (vuoto = quelli non ancora calibrati)")
    p.add_argument("--stato", action="store_true", help="stampa solo la calibrazione già registrata")
    p.add_argument("--tutti", action="store_true", help="ricalibra anche i modelli già calibrati")
    p.add_argument("--dati", default=None, help="cartella dei dati (default: quella dell'utente)")
    a = p.parse_args(argv)
    cartella = Path(a.dati) if a.dati else cartella_dati()
    motori = [m for m in scopri() if m.tipo == "ollama"]
    if not motori:
        print("Ollama non risponde su 127.0.0.1:11434: aprilo e riprova.", file=sys.stderr)
        return 2
    motore = motori[0]
    digests = dict(getattr(motore, "digests", {}) or {})
    installati = list(motore.modelli)
    if a.stato:
        print(tabella(stato_modelli(cartella, [(n, digests.get(n, "")) for n in installati])))
        return 0
    if a.modelli:
        ignoti = [m for m in a.modelli if m not in installati]
        if ignoti:
            print(f"Modelli non installati su Ollama: {', '.join(ignoti)}", file=sys.stderr)
            return 2
        da_fare = list(a.modelli)
    else:
        voci = {v["nome"]: v for v in stato_modelli(cartella, [(n, digests.get(n, "")) for n in installati])}
        da_fare = [n for n in installati if a.tutti or voci[n]["stato"] != "calibrato"]
    if not da_fare:
        print("Tutti i modelli installati sono già calibrati (--tutti per rifarli).")
        print(tabella(stato_modelli(cartella, [(n, digests.get(n, "")) for n in installati])))
        return 0
    inizio = time.monotonic()
    for ev in calibra(motore, da_fare, cartella, digests=digests):
        if ev["tipo"] == "progresso":
            print(ev["testo"], flush=True)
        elif ev["tipo"] == "errore":
            print(ev["testo"], file=sys.stderr, flush=True)
        elif ev["tipo"] == "fine":
            print(f"Calibrati {len(ev['calibrati'])} modelli in {time.monotonic() - inizio:.0f} s.\n")
    print(tabella(stato_modelli(cartella, [(n, digests.get(n, "")) for n in installati])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
