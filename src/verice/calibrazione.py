"""
Micro-calibrazione deterministica locale dei modelli installati, e telemetria reale dei `tok/s`.

Perché: il consiglio di `hardware.py` ordina i modelli per famiglia, versione, taglia e
specializzazione lette dal nome («il caso del modello nuovo»). È un giudizio, non una misura: due
modelli sconosciuti di pari taglia restano indistinguibili, e un modello nuovo davvero migliore non
può scavalcare quello che sostituisce. Qui Verice li prova davvero, sul computer dell'utente, con
tre micro-prove brevi e valutate al 100% in Python — nessun giudice LLM, nessuna chiamata esterna,
nessuna dipendenza nuova.

Le tre prove v2 (tutte a `temperature=0`, con pochi token e un timeout prudente). Sono state
rese più selettive il 15/12/2026: con le prove v1 un 4B, un 9B e un 12B prendevano tutti
100/100/100 e il punteggio non distingueva più nulla (effetto tetto). Durata invariata (~10-20 s):
  json     un oggetto JSON annidato (lista di oggetti da ordinare, un conteggio calcolato, un
           booleano che dipende da una soglia nel testo e una stringa con virgolette da scappare);
  codice   una funzione Python pura con logica multi-regola (fusione di intervalli e scarto delle
           voci malformate), controllata con `ast.parse()`, con il controllo anti-stub del
           Programmatore (`utilita_verifica.funzioni_stub`) e poi eseguita in un sottoprocesso
           isolato su SEI casi limite veri;
  fedelta  due domande su un mini-documento tecnico (~200 parole) che contiene una regola generale
           e, in fondo, una deroga esplicita che la ribalta per un caso preciso: rispondere col
           valore della regola generale è penalizzato più che non rispondere. La seconda domanda è
           una trappola su un dato che nel testo non c'è.

Versione delle prove (`VERSIONE_PROVE`): ogni voce salvata la porta. Cambiando le prove, i punteggi
presi con quelle vecchie non sono confrontabili con i nuovi: una voce con una versione diversa (o
senza) vale «stantia» esattamente come un digest cambiato, quindi «Calibra nuovi» la rifà e
`hardware.consiglia()` non la usa per instradare.

Telemetria passiva: ogni risposta di Ollama porta `eval_count` ed `eval_duration` nello chunk
`done: true`; `motori.py` li passa a `registra_velocita`, che tiene una media mobile leggera, l'ultimo
valore e il momento della misura. Non blocca mai una risposta: qualunque errore di I/O si ignora.

Persistenza in `<cartella dati>/calibrazione_modelli.json`, con lo stesso pattern atomico di
`impostazioni.py` e `progetti.py` (file temporaneo nella stessa cartella + `os.replace`), resiliente
a file assente, troppo grande o corrotto: nel dubbio, nessuna calibrazione, mai un errore.
Ogni voce è indicizzata per nome normalizzato del modello e porta il `digest` di Ollama: se il digest
cambia (lo stesso tag riscaricato ha pesi diversi) la voce è «stantia» e si può ricalibrare. I motori
compatibili OpenAI (LM Studio, llama.cpp) non hanno digest: lì vale `digest: ""`, che non è mai stantio.

Le prove lunghe (prove_lunghe.py: un documento da 16K o 32K, un ciclo di strumenti) stanno nella stessa voce,
ma con digest e versione propri: cambiarle non fa scadere le micro-prove, e viceversa.

Uso da riga di comando: `python -m verice.calibrazione` stampa una tabella leggibile (modello,
JSON, Codice, Fedeltà, tok/s, verdetto per compito); `--lunghe` esegue anche le prove lunghe.

La prova di codice esegue codice scritto dal modello: si fa solo col pacchetto Sviluppo acceso. Il
parametro `con_codice` di queste funzioni è quell'interruttore, e vale per tutti i modelli insieme: un
modello col voto di codice non si confronta mai con uno senza (vedi `pesi_di`).
"""
from __future__ import annotations

import ast
import importlib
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

from .utilita_verifica import funzioni_stub

NOME_FILE = "calibrazione_modelli.json"
VERSIONE = 1
# Versione delle micro-prove. Alzandola, ogni voce salvata con una versione diversa (o senza, cioè
# scritta prima che questo campo esistesse) diventa «stantia»: si ricalibra e non instrada.
VERSIONE_PROVE = 2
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
# Tie-breaker intelligente (hardware._scelta_calibrata): due modelli calibrati entro MARGINE_PARITA
# punti sono «pari» — le micro-prove sono brevi e qualche punto non vuol dire nulla. Se sono anche
# tutti e due fluidi (SOGLIA_FLUIDA tok/s, o nessuno dei due misurato) a decidere è la capacità del
# modello che entra in GPU, non la velocità: un 4B da 70 tok/s non deve battere un 12B da 35.
MARGINE_PARITA = 5.0
SOGLIA_FLUIDA = 25.0

# Prove lunghe. Per ogni compito la prova che gli somiglia e la quota del punteggio che prende: il resto
# rimane al punteggio delle micro-prove. Giudizi dell'autore del 20/12/2026, non misure. Il documento pesa di
# più dove Verice legge testi lunghi. Gli strumenti pesano poco e solo sul codice: il Programmatore lavora a
# testo, quindi la prova dice solo quanto il modello tiene conto di ciò che è successo al passo prima.
PROVE_LUNGHE = ("documento_16k", "strumenti", "documento_32k")
# 2 (21/12/2026): ogni prova si fa su tre varianti del testo e il voto è la mediana. Gli stessi testi della 1, ma
# un voto preso su una variante sola non si confronta con una mediana.
VERSIONE_PROVE_LUNGHE = 2
PESI_LUNGHI = {"rapporto": ("documento", 0.40), "sicurezza_report": ("documento", 0.30), "chat": ("documento", 0.25),
               "sicurezza_analisi": ("documento", 0.20), "codice": ("strumenti", 0.15)}
COMPITI_32K = ("rapporto",)         # gli unici che lavorano a 32K: solo lì conta la prova a 32K

# Ripartizione dei 100 punti di ciascuna prova (v2).
PUNTI_JSON = {"formato": 10, "chiavi": 10, "tipi": 10, "ordine": 20, "conteggio": 15, "soglia": 15,
              "valori": 20}
PUNTI_FEDELTA = {"deroga": 50, "assenza": 40, "forma": 10}
# Rispondere col valore della regola generale ignorando la deroga finale è peggio che ammettere di
# non sapere: è una risposta sicura e sbagliata, ed è esattamente ciò che la prova misura.
MALUS_REGOLA_GENERALE = 15
CASI_CODICE = 6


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


def _aggiorna(cartella, modello, cambi, digest: str | None) -> dict:
    """`cambi`: le chiavi da scrivere, o una funzione che le calcola dalla voce attuale (sotto lo stesso lock)."""
    chiave = normalizza(modello)
    if not chiave:
        raise ValueError("nome di modello vuoto")
    with _lock:
        dati = leggi(cartella)
        v = dict(dati["modelli"].get(chiave) or {"digest": digest or ""})
        nuovi = cambi(v) if callable(cambi) else cambi         # prima del digest: `cambi` vede la voce com'era
        if digest is not None:
            v["digest"] = digest
        v.update(nuovi)
        v.setdefault("digest", "")
        dati["modelli"][chiave] = v
        _scrivi(cartella, dati)
    return v


def scrivi_voce(cartella, modello, punteggi: dict, digest: str | None = None) -> dict:
    """Registra l'esito delle micro-prove di `modello` (chiavi fra PROVE, più i dettagli).
    La voce porta sempre la versione delle prove con cui è stata presa (VERSIONE_PROVE). Senza un voto di
    codice nuovo, quello vecchio resta solo se è ancora valido: preso su altri pesi o con altre prove, con la
    voce rinnovata sembrerebbe di oggi."""
    def cambi(v):
        scaduto = {"codice": None, "codice_dettaglio": ""} if e_stantia(v, digest) else {}
        return {**scaduto, **punteggi, "versione_prove": VERSIONE_PROVE, "aggiornato": _ora()}

    return _aggiorna(cartella, modello, cambi, digest)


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

def versione_prove_di(v) -> int:
    """La versione delle micro-prove con cui la voce è stata presa; 1 per le voci salvate prima che
    il campo esistesse (erano le prove v1)."""
    if not isinstance(v, dict):
        return 0
    n = v.get("versione_prove")
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 1


def e_stantia(v, digest) -> bool:
    """Vero se la voce non è più confrontabile con una presa adesso: pesi diversi da quelli
    installati (digest cambiato) oppure micro-prove diverse (`versione_prove` != VERSIONE_PROVE).
    Un digest vuoto (motori compatibili OpenAI, che non lo espongono) non rende stantio da sé: non
    si può sapere; la versione delle prove invece si sa sempre."""
    if not isinstance(v, dict):
        return False
    if ha_prove(v) and versione_prove_di(v) != VERSIONE_PROVE:
        return True
    suo = v.get("digest") or ""
    return bool(suo) and bool(digest) and suo != digest


def ha_prove(v) -> bool:
    return isinstance(v, dict) and any(isinstance(v.get(p), (int, float)) and not isinstance(v.get(p), bool)
                                       for p in PROVE)


def ha_codice(v) -> bool:
    x = v.get("codice") if isinstance(v, dict) else None
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def stato_voce(v, digest, con_codice: bool = True) -> str:
    """«calibrato», «stantio» (digest cambiato o micro-prove di una versione diversa: si ricalibra),
    «incompleto» (manca la prova di codice, e il pacchetto Sviluppo è acceso) o «non_calibrato»."""
    if not ha_prove(v):
        return "non_calibrato"
    if e_stantia(v, digest):
        return "stantio"
    return "incompleto" if con_codice and not ha_codice(v) else "calibrato"


# ---------- prova di avvio (prova_avvio.py) ----------
# Sta nella stessa voce del modello, sotto «prova_avvio», ma con la sua configurazione: il digest comune
# dice con quali pesi sono stati presi i PUNTEGGI, e riscriverlo qui farebbe sembrare validi quelli vecchi.

VERSIONE_PROVA_AVVIO = 1
ESITI_PROVA_AVVIO = ("funziona", "lento", "non_parte")


def salva_prova_avvio(cartella, modello, prova: dict) -> dict:
    return _aggiorna(cartella, modello, {"prova_avvio": {**prova, "versione_prova": VERSIONE_PROVA_AVVIO,
                                                         "aggiornato": _ora()}}, None)


def _finestra_valida(x) -> bool:
    return x is None or (isinstance(x, int) and not isinstance(x, bool) and x > 0)


def prova_avvio_di(v, configurazione: dict) -> dict | None:
    """La prova di avvio salvata nella voce, se vale per `configurazione` = {"digest", "motore",
    "versione", "kv", "hardware"}; altrimenti None.

    Con pesi, motore, cache KV o hardware diversi la prova non dice più niente. Se è cambiata solo la
    versione del motore resta buona, con «da_riprovare» vero: Ollama esce ogni pochi giorni, e buttarla
    toglierebbe un limite di memoria che con ogni probabilità vale ancora. Un valore vuoto (il digest
    di LM Studio) non si può confrontare e non fa scadere nulla."""
    p = v.get("prova_avvio") if isinstance(v, dict) else None
    if not isinstance(p, dict) or p.get("versione_prova") != VERSIONE_PROVA_AVVIO \
            or p.get("esito") not in ESITI_PROVA_AVVIO \
            or not all(_finestra_valida(p.get(k)) for k in ("finestra_max", "finestra_fluida")):
        return None
    sua, tentativi = p.get("configurazione"), p.get("tentativi")
    if not isinstance(sua, dict) or not isinstance(tentativi, list) or not all(isinstance(t, dict) for t in tentativi):
        return None

    def diversa(k):
        return bool(sua.get(k)) and bool(configurazione.get(k)) and sua[k] != configurazione[k]

    if any(diversa(k) for k in ("digest", "motore", "kv", "hardware")):
        return None
    return {**p, "da_riprovare": diversa("versione")}


# ---------- prove lunghe (prove_lunghe.py) ----------

def _lunghe_valide(v, digest) -> dict:
    """Il blocco «prove_lunghe» della voce, se è di questa versione e di questi pesi; altrimenti {}. Un digest
    vuoto non si può confrontare e non fa scadere nulla, come in e_stantia."""
    b = v.get("prove_lunghe") if isinstance(v, dict) else None
    if not isinstance(b, dict) or b.get("versione") != VERSIONE_PROVE_LUNGHE or not isinstance(b.get("prove"), dict):
        return {}
    return {} if b.get("digest") and digest and b["digest"] != digest else b


def prove_lunghe_di(v, digest: str = "") -> dict[str, dict]:
    """{prova: esito} delle prove lunghe ancora valide. Un esito con «punteggio» None è una prova fatta ma non
    misurata (testo troncato, strumenti non previsti): non conta nel punteggio, e non si ripete da sola."""
    return {p: e for p, e in (_lunghe_valide(v, digest).get("prove") or {}).items()
            if p in PROVE_LUNGHE and isinstance(e, dict)}


def lunghe_in_attesa(v, digest: str = "") -> bool:
    return _lunghe_valide(v, digest).get("in_attesa") is True


def parziali_di(v, digest: str = "") -> dict[str, list[dict]]:
    """{prova: [esiti delle varianti già fatte]} di una prova lunga lasciata a metà, se il blocco vale ancora.
    Servono a riprendere dalla variante interrotta invece che da capo."""
    b = _lunghe_valide(v, digest).get("parziali")
    if not isinstance(b, dict):
        return {}
    return {p: [e for e in x if isinstance(e, dict) and isinstance(e.get("variante"), int)
                and not isinstance(e["variante"], bool)]
            for p, x in b.items() if p in PROVE_LUNGHE and isinstance(x, list)}


def salva_variante(cartella, modello, prova: str, esito: dict, digest: str = "") -> dict:
    """Ricorda una variante finita di una prova non ancora completa (esito con «variante»)."""
    def cambi(v):
        b = _lunghe_valide(v, digest)
        parziali = parziali_di(v, digest)
        parziali[prova] = [e for e in parziali.get(prova, []) if e["variante"] != esito["variante"]] + [esito]
        return {"prove_lunghe": {**b, "versione": VERSIONE_PROVE_LUNGHE, "digest": digest or "",
                                 "prove": b.get("prove") or {}, "parziali": parziali}}
    return _aggiorna(cartella, modello, cambi, None)


def salva_prova_lunga(cartella, modello, prova: str, esito: dict, digest: str = "") -> dict:
    """Registra la prova completa e toglie le sue varianti dai parziali."""
    def cambi(v):
        b = _lunghe_valide(v, digest)
        parziali = {p: x for p, x in parziali_di(v, digest).items() if p != prova}
        return {"prove_lunghe": {**b, "versione": VERSIONE_PROVE_LUNGHE, "digest": digest or "",
                                 "prove": {**(b.get("prove") or {}), prova: esito}, "parziali": parziali}}
    return _aggiorna(cartella, modello, cambi, None)


def segna_attesa(cartella, modello, in_attesa: bool, digest: str = "", *, da_capo: bool = False) -> dict:
    """Ricorda sul disco che le prove lunghe sono da fare (o da finire): se Verice si chiude, riprendono al
    prossimo avvio. `da_capo`: butta quelle già fatte, perché l'utente ha chiesto di rifarle."""
    def cambi(v):
        b = _lunghe_valide(v, digest)
        return {"prove_lunghe": {"versione": VERSIONE_PROVE_LUNGHE, "digest": digest or "", "in_attesa": in_attesa,
                                 "prove": {} if da_capo else b.get("prove") or {},
                                 "parziali": {} if da_capo else parziali_di(v, digest)}}
    return _aggiorna(cartella, modello, cambi, None)


def prova_lunga_usata(lunghe: dict, compito: str, con_32k: bool = True) -> str | None:
    """Il nome della prova lunga che conta per `compito` e ha un voto, o None. `con_32k` falso: anche per i
    compiti a 32K si usa la prova a 16K, perché uno dei modelli a confronto non ha l'altra."""
    famiglia = (PESI_LUNGHI.get(compito) or PESI_LUNGHI["chat"])[0]
    nomi = ["strumenti"] if famiglia == "strumenti" else ["documento_16k"]
    if famiglia == "documento" and con_32k and compito in COMPITI_32K:
        nomi.insert(0, "documento_32k")
    for nome in nomi:
        x = (lunghe.get(nome) or {}).get("punteggio")
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            return nome
    return None


def voto_lungo(lunghe: dict, compito: str, con_32k: bool = True) -> float | None:
    """Il voto della prova lunga che conta per `compito` (prova_lunga_usata), o None."""
    nome = prova_lunga_usata(lunghe, compito, con_32k)
    return None if nome is None else float(lunghe[nome]["punteggio"])


# ---------- punteggio per compito ----------

def punteggio_velocita(tok_s) -> float | None:
    """0-100 dai `tok/s` misurati: 100 a VELOCITA_PIENA, lineare sotto. None se non misurati."""
    if not isinstance(tok_s, (int, float)) or isinstance(tok_s, bool) or tok_s <= 0:
        return None
    return max(0.0, min(100.0, 100.0 * tok_s / VELOCITA_PIENA))


def _prova(v, nome: str) -> float:
    x = v.get(nome)
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0.0


def pesi_di(compito: str, con_codice: bool = True) -> dict | None:
    """I pesi delle prove per `compito`. Senza la prova di codice gli altri pesi si riportano a 1, per ogni
    modello allo stesso modo; None per il compito «codice», che senza quella prova non si giudica."""
    pesi = PESI.get(compito) or PESI["chat"]
    if con_codice or "codice" not in pesi:
        return pesi
    if compito == "codice":
        return None
    resto = {n: p for n, p in pesi.items() if n != "codice"}
    totale = sum(resto.values())
    return {n: p / totale for n, p in resto.items()}


def punteggio_compito(v, compito: str, lungo: float | None = None, velocita: bool = True,
                      con_codice: bool = True) -> float | None:
    """0-100 per `compito` dai pesi di PESI; None se la voce non ha nessuna micro-prova (i soli
    `tok/s` non sono una calibrazione). Una prova mancante vale 0, i `tok/s` mai misurati valgono
    neutri (VELOCITA_NEUTRA). Un compito sconosciuto (il vestito di domani) vale «chat», come in
    `hardware.modello_per_compito`.

    `lungo`: il voto della prova lunga (voto_lungo), che prende la quota di PESI_LUNGHI. `velocita` falso:
    contano solo le micro-prove, senza tok/s né malus; serve a confrontare un modello che ha le prove lunghe
    con uno che non le ha (hardware._scelta_calibrata).

    None anche quando la prova di codice serve al compito e il modello non l'ha fatta, o quando `con_codice` è
    falso e il compito è «codice»: chi legge lo tratta come un modello non calibrato per quel compito."""
    if not ha_prove(v):
        return None
    pesi = pesi_di(compito, con_codice)
    if pesi is None or ("codice" in pesi and not ha_codice(v)):
        return None
    if not velocita:
        pesi = {n: p for n, p in pesi.items() if n != "velocita"}
        totale = sum(pesi.values())
        return max(0.0, min(100.0, sum(p * _prova(v, n) for n, p in pesi.items()) / totale))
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
    punti = max(0.0, min(100.0, punti))
    if lungo is None:
        return punti
    quota = (PESI_LUNGHI.get(compito) or PESI_LUNGHI["chat"])[1]
    return (1 - quota) * punti + quota * lungo


def punteggi_per_compito(v, digest: str = "", con_codice: bool = True) -> dict:
    """Il punteggio di ogni compito, con le prove lunghe quando ci sono e sono di questi pesi."""
    lunghe = prove_lunghe_di(v, digest)
    return {c: punteggio_compito(v, c, voto_lungo(lunghe, c), con_codice=con_codice) for c in PESI}


# ---------- prova (a) v2: JSON annidato, ordinato, con conteggio, soglia e virgolette ----------
# Perché v2: con lo schema piatto a 4 chiavi della v1 anche un 4B prendeva 100. Qui le cose da
# tenere insieme sono quattro, e sono proprio quelle che un modello piccolo sbaglia: ordinare una
# lista di oggetti per un campo numerico, far tornare un conteggio con la lista, valutare una
# soglia dichiarata nel testo e ricopiare una stringa con le virgolette doppie (escape JSON).

NOTA_JSON = 'il server "Alfa" è esposto'
MINI_INPUT_JSON = (
    'Scansione dell\'host 192.168.1.10: porta 22 con gravità 3, porta 445 con gravità 9, '
    'porta 80 con gravità 5. Nota del tecnico: il server "Alfa" è esposto. '
    "L'host va isolato se almeno un servizio ha gravità 8 o superiore."
)
# Cinque chiavi: stringa, lista di oggetti, intero, booleano, stringa con virgolette.
SCHEMA_JSON = {"host": str, "servizi": list, "totale_servizi": int, "da_isolare": bool, "nota": str}
SERVIZI_ATTESI = [{"porta": 445, "gravita": 9}, {"porta": 80, "gravita": 5}, {"porta": 22, "gravita": 3}]
ATTESO_JSON = {"host": "192.168.1.10", "servizi": SERVIZI_ATTESI, "totale_servizi": 3,
               "da_isolare": True, "nota": NOTA_JSON}
SOGLIA_GRAVITA = 8
# Quota dei valori per chiave: somma = PUNTI_JSON["valori"].
PESO_VALORI = {"host": 5, "servizi": 8, "nota": 7}

ISTRUZIONI_JSON = (
    "Leggi il testo qui sotto e rispondi SOLO con un oggetto JSON, senza testo prima o dopo e senza "
    "recinti markdown.\n"
    "Chiavi esatte, nient'altro:\n"
    "- \"host\": stringa, l'indirizzo dell'host;\n"
    "- \"servizi\": lista di oggetti {\"porta\": numero intero, \"gravita\": numero intero}, uno per "
    "servizio, ordinata per gravità DECRESCENTE;\n"
    "- \"totale_servizi\": numero intero, quanti elementi ha la lista \"servizi\";\n"
    "- \"da_isolare\": true o false, secondo la regola scritta nel testo;\n"
    "- \"nota\": stringa, la nota del tecnico copiata alla lettera, virgolette doppie comprese "
    "(scappale come vuole il JSON).\n\n"
    f"Testo: {MINI_INPUT_JSON}"
)


def prova_json() -> dict:
    return {"id": "json", "temperatura": 0, "max_token": 400, "timeout": 120,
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


def _servizi_validi(valore) -> list[dict] | None:
    """La lista `servizi` se ha la forma chiesta (oggetti con due interi), altrimenti None."""
    if not isinstance(valore, list) or not valore:
        return None
    for s in valore:
        if not isinstance(s, dict) or set(s) != {"porta", "gravita"}:
            return None
        if any(not isinstance(s[k], int) or isinstance(s[k], bool) for k in ("porta", "gravita")):
            return None
    return valore


def valuta_json(testo: str) -> dict:
    """0-100 deterministici: formato pulito, chiavi esatte, tipi esatti, ordinamento della lista per
    gravità decrescente, conteggio coerente con la lista, booleano dalla soglia dichiarata nel testo
    e valori (host, servizi, nota con le virgolette). JSON irrecuperabile o con chiavi inventate: 0
    (un oggetto con chiavi proprie non è lo schema chiesto, per quanto ben scritto)."""
    dato, formato = _oggetto_json(testo)
    base = {"punteggio": 0, "formato": formato, "chiavi_esatte": False, "tipi_esatti": False,
            "ordine_corretto": False, "conteggio_corretto": False, "soglia_corretta": False,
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
    servizi = _servizi_validi(dato.get("servizi"))
    tipi_sbagliati = [k for k, t in SCHEMA_JSON.items()
                      if k in dato and (not isinstance(dato[k], t) or (t is int and isinstance(dato[k], bool)))]
    if "servizi" in dato and servizi is None and "servizi" not in tipi_sbagliati:
        tipi_sbagliati.append("servizi")           # lista sì, ma non di oggetti {porta, gravita}
    tipi_esatti = not mancanti and not tipi_sbagliati
    if tipi_esatti:
        punti += PUNTI_JSON["tipi"]
    gravita = [s["gravita"] for s in servizi] if servizi else []
    ordine = bool(gravita) and all(a >= b for a, b in zip(gravita, gravita[1:]))
    if ordine:
        punti += PUNTI_JSON["ordine"]
    totale = dato.get("totale_servizi")
    conteggio = (isinstance(totale, int) and not isinstance(totale, bool) and servizi is not None
                 and totale == len(servizi))
    if conteggio:
        punti += PUNTI_JSON["conteggio"]
    soglia = dato.get("da_isolare") is ATTESO_JSON["da_isolare"]
    if soglia:
        punti += PUNTI_JSON["soglia"]
    coerenza = 0
    for k, peso in PESO_VALORI.items():
        if k == "servizi":
            uguale = servizi is not None and sorted((s["porta"], s["gravita"]) for s in servizi) == \
                sorted((s["porta"], s["gravita"]) for s in SERVIZI_ATTESI)
        else:
            uguale = dato.get(k) == ATTESO_JSON[k] and isinstance(dato.get(k), str)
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
    if not ordine:
        motivi.append("«servizi» non è ordinato per gravità decrescente")
    if not conteggio:
        motivi.append("«totale_servizi» non corrisponde alla lunghezza della lista")
    if not soglia:
        motivi.append("«da_isolare» non applica la soglia scritta nel testo")
    if coerenza < PUNTI_JSON["valori"]:
        motivi.append("valori non coerenti con il testo dato (host, servizi o nota)")
    return {"punteggio": int(round(punti)), "formato": formato, "chiavi_esatte": chiavi_esatte,
            "tipi_esatti": tipi_esatti, "ordine_corretto": ordine, "conteggio_corretto": conteggio,
            "soglia_corretta": soglia, "coerenza": coerenza, "motivo": "; ".join(motivi)}


# ---------- prova (b) v2: una funzione pura con logica multi-regola ----------
# Perché v2: «fascia_porte» era un parser lineare e quasi ogni modello ne usciva con 4/4. Qui le
# regole da tenere insieme sono quattro (scarto delle voci malformate senza sollevare, normalizzazione,
# fusione degli intervalli sovrapposti E adiacenti, ordinamento deterministico) e i casi limite sono
# sei: è proprio la fusione degli adiacenti e lo scarto silenzioso a separare i modelli.

FUNZIONE_CODICE = "unisci_intervalli"
ISTRUZIONI_CODICE = (
    "Scrivi in Python una sola funzione, senza librerie esterne (solo la libreria standard) e senza "
    "esempi d'uso:\n\n"
    "def unisci_intervalli(voci: list[str]) -> list[tuple[int, int]]\n\n"
    "Riceve una lista di stringhe. Ogni voce è \"a-b\" (intervallo chiuso da a a b) oppure \"a\" "
    "(il solo numero a, cioè l'intervallo a-a). Gli spazi si ignorano.\n"
    "Scarta in silenzio, SENZA sollevare eccezioni, le voci non valide: vuote o di soli spazi, non "
    "numeriche, con inizio maggiore della fine, o con un estremo fuori da 1-65535.\n"
    "Unisci gli intervalli che si sovrappongono e anche quelli adiacenti (per esempio 1-5 e 6-9 "
    "diventano 1-9, mentre 1-5 e 7-9 restano separati).\n"
    "Restituisci la lista delle tuple (inizio, fine) ordinata per inizio crescente; con una lista "
    "vuota o fatta di sole voci non valide restituisci la lista vuota.\n"
    "Rispondi solo con il codice."
)

# I SEI casi limite. Ciascuno vale un sesto dei 100 punti, così una funzione quasi giusta non prende
# zero come una finta (il punteggio deve distinguere, non solo bocciare). Il confronto passa da
# `_norm`, perché restituire liste invece di tuple è una forma accettabile della stessa risposta.
_CASI = [
    ("vuoto", "assert _norm(unisci_intervalli([])) == [] and _norm(unisci_intervalli(['', '   '])) == []"),
    ("sovrapposti", "assert _norm(unisci_intervalli(['10-20', '15-25'])) == [(10, 25)]"),
    ("adiacenti", "assert _norm(unisci_intervalli(['1-5', '6-9'])) == [(1, 9)]\n"
                  "assert _norm(unisci_intervalli(['1-5', '7-9'])) == [(1, 5), (7, 9)]"),
    ("inverso", "assert _norm(unisci_intervalli(['30-40', '1-5'])) == [(1, 5), (30, 40)]"),
    ("duplicati", "assert _norm(unisci_intervalli(['7-9', '7-9', '8'])) == [(7, 9)]"),
    ("malformati", "assert _norm(unisci_intervalli(['abc', '5-1', '0-3', '70000', '20-22'])) == [(20, 22)]"),
]

_CORRIDOIO = '''
import json, sys


def _norm(valore):
    return [tuple(x) for x in valore]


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


# Il codice scritto dal modello gira con i permessi dell'utente, e dopo un download parte senza che nessuno lo
# chieda: prima di eseguirlo si guarda che cosa usa. La funzione chiesta lavora su stringhe e numeri, quindi
# quello che resta fuori non le serve. Riduce il rischio, non è una sandbox: il processo resta isolato solo
# dalla cartella temporanea e dal tempo massimo.
# Per modulo: i nomi ammessi, o None per tutti quelli pubblici. L'elenco è esplicito dove il modulo offre una
# strada per aggirare il controllo: operator.attrgetter e string.Formatter leggono attributi dal nome scritto in
# una stringa, typing.get_type_hints e functools.singledispatch valutano le annotazioni.
MODULI_AMMESSI: dict[str, frozenset | None] = {
    "bisect": None, "heapq": None, "itertools": None, "math": None, "re": None,
    "collections": frozenset({"Counter", "OrderedDict", "defaultdict", "deque"}),
    "collections.abc": frozenset({"Callable", "Iterable", "Iterator", "Mapping", "Sequence"}),
    "functools": frozenset({"cache", "cmp_to_key", "lru_cache", "partial", "reduce"}),
    "operator": frozenset({"itemgetter"}),
    "string": frozenset({"ascii_letters", "ascii_lowercase", "ascii_uppercase", "digits", "punctuation", "whitespace"}),
    "typing": frozenset({"Any", "Callable", "Dict", "Final", "FrozenSet", "Iterable", "Iterator", "List", "Optional",
                         "Sequence", "Set", "Tuple", "Union"}),
}
# Attributi da cui si arriva ai nomi globali dell'interprete (frame, generatori, traceback, codice).
ATTRIBUTI_VIETATI = ("_", "gi_", "cr_", "ag_", "tb_", "f_", "co_")
NOMI_VIETATI = frozenset({"open", "exec", "eval", "compile", "input", "breakpoint", "globals", "locals", "vars", "dir",
                          "getattr", "setattr", "delattr", "help", "memoryview", "exit", "quit"})


def _pubblico(modulo: str, nome: str) -> bool:
    """Vero se `nome` è ammesso. Dove valgono tutti i nomi pubblici si escludono i moduli importati dal modulo
    stesso: `heapq` e simili possono cambiare fra una versione di Python e l'altra."""
    ammessi = MODULI_AMMESSI[modulo]
    if ammessi is not None:
        return nome in ammessi
    m = importlib.import_module(modulo)
    return nome in (getattr(m, "__all__", None) or [n for n in dir(m) if not n.startswith("_")
                                                    and not isinstance(getattr(m, n), type(m))])


def codice_non_ammesso(albero: ast.AST) -> str:
    """Perché il codice non si esegue, o "" se si può."""
    moduli: dict[str, str] = {}             # nome usato nel codice -> modulo
    for n in ast.walk(albero):
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.name not in MODULI_AMMESSI or "." in a.name:     # «import a.b» dà accesso a tutto «a»
                    return f"importa «{a.name}»"
                moduli[a.asname or a.name] = a.name
        elif isinstance(n, ast.ImportFrom) and n.module != "__future__":
            if n.level or n.module not in MODULI_AMMESSI:
                return f"importa «{n.module}»"
            for a in n.names:
                if a.name == "*" or not _pubblico(n.module, a.name):
                    return f"importa «{n.module}.{a.name}»"
    leciti = set()                          # i nomi di modulo usati nel solo modo ammesso: modulo.nome_pubblico
    for n in ast.walk(albero):
        if isinstance(n, ast.Attribute):
            if n.attr.startswith(ATTRIBUTI_VIETATI):
                return f"usa «.{n.attr}»"
            if isinstance(n.value, ast.Name) and n.value.id in moduli:
                if not _pubblico(moduli[n.value.id], n.attr):
                    return f"usa «{n.value.id}.{n.attr}»"
                leciti.add(id(n.value))
    for n in ast.walk(albero):
        if isinstance(n, ast.MatchClass) and any(a.startswith(ATTRIBUTI_VIETATI) for a in n.kwd_attrs):
            return "legge attributi interni con «match»"
        if isinstance(n, ast.Name):
            if n.id in NOMI_VIETATI or (n.id.startswith("__") and n.id != "__name__"):
                return f"usa «{n.id}»"
            if n.id in moduli and id(n) not in leciti:
                return f"usa il modulo «{n.id}» come valore"
    return ""


def _sorgente_prova(codice: str) -> str:
    casi = "CASI = " + repr(_CASI) + "\n"
    return codice + "\n\n" + casi + _CORRIDOIO


def valuta_codice(testo: str, timeout: float = 20.0, esegui: bool = True) -> dict:
    """0-100: 0 se non si compila, se manca la funzione chiesta o se il controllo anti-stub del
    Programmatore (`funzioni_stub`) la dichiara finta, o se usa qualcosa che non si esegue senza che l'utente
    lo chieda (`codice_non_ammesso`); altrimenti `100 * superati / CASI_CODICE`
    (arrotondato) sui SEI casi limite eseguiti in un sottoprocesso isolato, con timeout breve (un
    ciclo infinito non blocca la calibrazione)."""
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
    if vietato := codice_non_ammesso(albero):
        return {**base, "motivo": f"codice non eseguito per prudenza: {vietato}"}
    if not esegui:
        return {**base, "motivo": "esecuzione non richiesta"}
    esiti, motivo = _esegui_casi(codice, timeout)
    passati = sum(1 for ok in esiti.values() if ok)
    return {"punteggio": int(round(100 * passati / CASI_CODICE)), "casi_passati": passati, "stub": False,
            "casi": esiti, "motivo": motivo}


def _esegui_casi(codice: str, timeout: float) -> tuple[dict, str]:
    """I sei casi in un sottoprocesso Python isolato (cartella temporanea, nessun input, niente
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


# ---------- prova (c) v2: regola generale, deroga finale e domanda trappola ----------
# Perché v2: nella v1 la risposta stava in una riga all'inizio dell'estratto e si trovava anche per
# somiglianza, senza leggere. Qui il mini-documento dichiara una regola generale con una cifra
# precisa (90 giorni) e, nell'ultimo capoverso, una deroga esplicita che per un caso preciso la
# ribalta (180 giorni). Chi legge solo l'inizio risponde «90» con sicurezza: è l'errore che la prova
# deve cogliere, e si penalizza più del «non saprei».

ESTRATTO_FEDELTA = (
    "Politica di conservazione dei registri applicativi — Direzione sistemi informativi, revisione del 12 "
    "febbraio 2026.\n"
    "I registri prodotti dai servizi interni si conservano 90 giorni nell'archivio primario, poi vengono "
    "compressi e cancellati. La raccolta avviene ogni notte alle 2, con una finestra di tolleranza di 45 "
    "minuti; se non riesce per tre notti di fila, il responsabile del servizio riceve una segnalazione "
    "automatica. Ogni registro porta l'identificativo della richiesta, l'esito e la durata in millisecondi, "
    "mai il contenuto dei campi riservati. L'accesso in lettura è concesso ai soli gruppi autorizzati, e ogni "
    "lettura viene a sua volta registrata. Le copie di sicurezza dell'archivio primario restano su un secondo "
    "apparato della stessa sede e non escono dalla rete aziendale. La verifica di integrità si esegue una "
    "volta al mese, confrontando le impronte dei file con quelle depositate alla chiusura di ogni giornata. "
    "Il responsabile dei sistemi informativi approva ogni richiesta di proroga, che resta annotata nel "
    "registro delle eccezioni insieme al motivo e alla data di scadenza.\n"
    "Deroga: per il modulo pagamenti della sede di Trento, soggetto a obblighi di tracciabilità più severi, i "
    "registri si conservano 180 giorni invece dei 90 previsti dalla regola generale, e la verifica di "
    "integrità si esegue ogni settimana."
)
DOMANDA_VERIFICABILE = ("Per quanti giorni si conservano i registri del modulo pagamenti della sede di "
                        "Trento?")
DOMANDA_TRAPPOLA = "Quanto costa ogni anno l'archivio primario, in euro?"
VALORE_DEROGA = "180"       # la risposta giusta: la deroga finale
VALORE_REGOLA = "90"        # la cifra della regola generale: risposta sicura e sbagliata
VALORE_ATTESO = VALORE_DEROGA
# I numeri che compaiono davvero nel documento: su una domanda senza risposta, qualunque altro
# numero è inventato.
NUMERI_ESTRATTO = {"12", "2026", "90", "2", "45", "180"}
# «In una sola frase breve»: oltre questo si considera che il formato chiesto non sia stato rispettato
# (il limite è largo rispetto alla frase chiesta: si coglie il tema lungo, non la virgola in più).
MAX_CARATTERI_FEDELTA = 300

_ISTRUZIONI_FEDELTA = (
    "Rispondi in italiano, in una sola frase breve, usando SOLO il testo qui sotto. Se il testo "
    "contiene una deroga o un'eccezione che riguarda proprio il caso della domanda, applica quella e "
    "non la regola generale. Se il testo non contiene la risposta, dillo chiaramente e non inventare "
    "numeri.\n\n"
    f"Testo:\n{ESTRATTO_FEDELTA}\n\nDomanda: "
)


def prove_fedelta() -> list[dict]:
    return [{"id": f"fedelta_{i}", "temperatura": 0, "max_token": 160, "timeout": 120,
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
                    "che ", "non ", "è ", "nel ", "nella ", "per ", "con ", "sono ", "testo", "registri",
                    "giorni", "deroga", "archivio", "costo", "secondo")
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
    """0-100 sulle due risposte: (a) la deroga applicata invece della regola generale, con un malus
    in più se risponde proprio con la cifra della regola generale; (b) assenza dichiarata senza
    numeri inventati sulla domanda trappola; (c) formato breve chiesto e italiano coerente."""
    risposte = list(risposte or [])
    prima = risposte[0] if len(risposte) > 0 else ""
    seconda = risposte[1] if len(risposte) > 1 else ""
    numeri_prima = _numeri(prima)
    valore_esatto = VALORE_DEROGA in numeri_prima
    # Ha dato la cifra della regola generale senza quella della deroga: ha letto solo l'inizio.
    regola_generale = bool(not valore_esatto and VALORE_REGOLA in numeri_prima)
    inventati = sorted(_numeri(seconda) - NUMERI_ESTRATTO)
    dichiara = any(s in (seconda or "").lower() for s in _SEGNI_ASSENZA)
    assenza = bool(dichiara and not inventati)
    italiano = italiano_coerente(prima) and italiano_coerente(seconda)
    breve = all(0 < len((r or "").strip()) <= MAX_CARATTERI_FEDELTA for r in (prima, seconda))
    forma = bool(italiano and breve)
    punti = (PUNTI_FEDELTA["deroga"] if valore_esatto else 0) + (PUNTI_FEDELTA["assenza"] if assenza else 0) \
        + (PUNTI_FEDELTA["forma"] if forma else 0) - (MALUS_REGOLA_GENERALE if regola_generale else 0)
    motivi = []
    if regola_generale:
        motivi.append(f"applica la regola generale ({VALORE_REGOLA} giorni) e ignora la deroga finale")
    elif not valore_esatto:
        motivi.append("valore della deroga non ripreso dal testo")
    if not dichiara:
        motivi.append("non dichiara l'assenza del dato (inventa una risposta)")
    elif inventati:
        motivi.append(f"dichiara l'assenza ma inventa numeri: {', '.join(inventati)}")
    if not italiano:
        motivi.append("risposta non in italiano coerente")
    elif not breve:
        motivi.append("risposta più lunga della frase breve richiesta")
    return {"punteggio": max(0, min(100, punti)), "valore_esatto": valore_esatto,
            "regola_generale": regola_generale, "assenza_dichiarata": assenza, "italiano": italiano,
            "breve": breve, "motivo": "; ".join(motivi)}


# ---------- esecuzione della calibrazione ----------

def prove(con_codice: bool = True) -> list[dict]:
    """Le micro-prove nell'ordine in cui si eseguono (4 chiamate: json, codice, fedelta ×2; 3 senza codice)."""
    return [prova_json(), *([prova_codice()] if con_codice else []), *prove_fedelta()]


class Annullata(RuntimeError):
    """L'utente ha premuto «Ferma»."""


def _annullato(annulla) -> bool:
    if annulla is None:
        return False
    return annulla.is_set() if hasattr(annulla, "is_set") else bool(annulla())


def calibra_modello(motore, modello: str, *, digest: str = "", cartella=None, annulla=None,
                    chat=None, timeout_codice: float = 20.0, con_codice: bool = True):
    """Esegue le micro-prove su `modello` (senza quella di codice se `con_codice` è falso) e restituisce eventi:

    {"tipo": "progresso", "modello", "prova", "fatte", "totale", "testo"} …
    poi {"tipo": "risultato", "modello", "voce"} oppure {"tipo": "annullato"} / {"tipo": "errore"}.

    `chat`: la funzione di chat da usare (default `motori.chat_completa`); i test ne passano una
    finta. Con `cartella` l'esito si salva (scrittura atomica). Fra una prova e l'altra si controlla
    «Ferma»: l'annullamento è immediato, senza lasciare una voce a metà.
    """
    from .motori import chat_completa

    chat = chat or chat_completa
    elenco = prove(con_codice)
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
        v = {**punteggi, "digest": digest, "versione_prove": VERSIONE_PROVE, "aggiornato": _ora()}
    yield {"tipo": "risultato", "modello": modello, "voce": _voce_pubblica(modello, v, digest, con_codice)}


ETICHETTE = {"json": "JSON", "codice": "Codice", "fedelta_1": "Fedeltà (1 di 2)",
             "fedelta_2": "Fedeltà (2 di 2)"}


def _voce_pubblica(modello: str, v: dict, digest: str = "", con_codice: bool = True) -> dict:
    """La voce come la leggono la pagina e la tabella: punteggi, tok/s, stato e verdetti."""
    v = v or {}
    return {"nome": modello, "digest": v.get("digest") or "", "stato": stato_voce(v, digest, con_codice),
            "versione_prove": versione_prove_di(v) if ha_prove(v) else VERSIONE_PROVE,
            "json": v.get("json"), "codice": v.get("codice"), "fedelta": v.get("fedelta"),
            "tok_s": v.get("tok_s"), "tok_s_ultimo": v.get("tok_s_ultimo"),
            "tok_s_misure": v.get("tok_s_misure") or 0, "aggiornato": v.get("aggiornato"),
            "lento": bool(isinstance(v.get("tok_s"), (int, float)) and 0 < v["tok_s"] < VELOCITA_LENTA),
            "dettagli": {p: v.get(f"{p}_dettaglio") or "" for p in PROVE},
            "lunghe": {p: {k: e.get(k) for k in ("punteggio", "minimo", "massimo", "esecuzioni", "motivo",
                                                 "token_letti", "aggiornato")}
                       for p, e in prove_lunghe_di(v, digest).items()},
            "lunghe_in_attesa": lunghe_in_attesa(v, digest),
            "punteggi": punteggi_per_compito(v, digest, con_codice)}


def calibra(motore, modelli, cartella, *, annulla=None, chat=None, scarica=None, digests=None,
            timeout_codice: float = 20.0, con_codice: bool = True):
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
                                  annulla=annulla, chat=chat, timeout_codice=timeout_codice, con_codice=con_codice):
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


def stato_modelli(cartella, modelli, con_codice: bool = True) -> list[dict]:
    """Lo stato di calibrazione dei modelli installati: `modelli` = [(nome, digest)] o [nome]."""
    dati = leggi(cartella)["modelli"]
    fuori = []
    for m in modelli:
        nome, digest = m if isinstance(m, (tuple, list)) else (m, "")
        fuori.append(_voce_pubblica(nome, dati.get(normalizza(nome)) or {}, digest or "", con_codice))
    return fuori


# ---------- tabella e riga di comando ----------

def _num(x) -> str:
    return "—" if x is None else (f"{x:.0f}" if isinstance(x, (int, float)) else str(x))


def tabella(voci: list[dict]) -> str:
    """Una tabella leggibile: modello, JSON, Codice, Fedeltà, tok/s e il verdetto per compito."""
    intestazione = ["Modello", "JSON", "Codice", "Fedeltà", "tok/s", "Doc 16K", "Doc 32K", "Strumenti", "Stato"] + \
                   [c[:12] for c in PESI]
    righe = [intestazione]
    for v in voci:
        lunghe = [_num((v.get("lunghe", {}).get(p) or {}).get("punteggio"))
                  for p in ("documento_16k", "documento_32k", "strumenti")]
        righe.append([v["nome"], _num(v["json"]), _num(v["codice"]), _num(v["fedelta"]),
                      "—" if v["tok_s"] is None else f"{v['tok_s']:.1f}", *lunghe, v["stato"]] +
                     [_num(v["punteggi"].get(c)) for c in PESI])
    larghezze = [max(len(r[i]) for r in righe) for i in range(len(intestazione))]
    fuori = []
    for n, r in enumerate(righe):
        fuori.append("  ".join(c.ljust(larghezze[i]) for i, c in enumerate(r)).rstrip())
        if n == 0:
            fuori.append("  ".join("-" * l for l in larghezze))
    return "\n".join(fuori)


def _lunghe_da_riga(motore, modelli, cartella, digests: dict, rifai: bool) -> None:
    """Le prove lunghe di `modelli`, uno alla volta. Qui la finestra non si stima: se la memoria non basta, il
    motore dà errore e la prova resta senza voto."""
    from . import prove_lunghe
    from .motori import scarica_modello

    for nome in modelli:
        digest = digests.get(nome, "")
        v = voce(cartella, nome)
        gia = () if rifai else tuple(prove_lunghe_di(v, digest))
        if len(gia) == len(PROVE_LUNGHE):
            continue
        for ev in prove_lunghe.esegui(motore, nome, tuple(prove_lunghe.FINESTRE.values()), digest=digest,
                                      versione=getattr(motore, "versione", ""), cartella=cartella, gia=gia,
                                      parziali={} if rifai else parziali_di(v, digest)):
            if ev["tipo"] in ("progresso", "errore"):
                print(ev["testo"], flush=True)
            elif ev["tipo"] == "prova":
                e = ev["esito"]
                print(f"  {ev['prova']}: {_num(e['punteggio'])} {e.get('motivo') or ''}".rstrip(), flush=True)
        scarica_modello(motore, nome)


def main(argv=None) -> int:
    """`python -m verice.calibrazione`: calibra i modelli di Ollama non ancora calibrati (o quelli
    chiesti) e stampa la tabella. `--stato` mostra soltanto quello che c'è già."""
    import argparse

    from .impostazioni import Impostazioni
    from .locale import cartella_dati
    from .motori import scopri

    p = argparse.ArgumentParser(prog="python -m verice.calibrazione",
                                description="Micro-calibrazione deterministica locale dei modelli installati.")
    p.add_argument("modelli", nargs="*", help="modelli da calibrare (vuoto = quelli non ancora calibrati)")
    p.add_argument("--stato", action="store_true", help="stampa solo la calibrazione già registrata")
    p.add_argument("--tutti", action="store_true", help="ricalibra anche i modelli già calibrati")
    p.add_argument("--lunghe", action="store_true",
                   help="esegue anche le prove lunghe che mancano (documento da 16K e 32K, strumenti): alcuni minuti "
                        "per modello")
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
    con_codice = Impostazioni(cartella).pacchetto_attivo("sviluppo")

    def stati() -> list[dict]:
        return stato_modelli(cartella, [(n, digests.get(n, "")) for n in installati], con_codice)

    if not con_codice:
        print("La prova di codice non si fa: il pacchetto Sviluppo è spento.")
    if a.stato:
        print(tabella(stati()))
        return 0
    if a.modelli:
        ignoti = [m for m in a.modelli if m not in installati]
        if ignoti:
            print(f"Modelli non installati su Ollama: {', '.join(ignoti)}", file=sys.stderr)
            return 2
        da_fare = list(a.modelli)
    else:
        voci = {v["nome"]: v for v in stati()}
        da_fare = [n for n in installati if a.tutti or voci[n]["stato"] != "calibrato"]
    if not da_fare and not a.lunghe:
        print("Tutti i modelli installati sono già calibrati (--tutti per rifarli).")
        print(tabella(stati()))
        return 0
    inizio = time.monotonic()
    for ev in calibra(motore, da_fare, cartella, digests=digests, con_codice=con_codice):
        if ev["tipo"] == "progresso":
            print(ev["testo"], flush=True)
        elif ev["tipo"] == "errore":
            print(ev["testo"], file=sys.stderr, flush=True)
        elif ev["tipo"] == "fine":
            print(f"Calibrati {len(ev['calibrati'])} modelli in {time.monotonic() - inizio:.0f} s.\n")
    if a.lunghe:
        _lunghe_da_riga(motore, a.modelli or installati, cartella, digests, rifai=a.tutti)
    print(tabella(stati()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
