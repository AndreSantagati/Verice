"""
Prova di avvio di un modello, con passo indietro automatico.

Perché: hardware.py decide dove gira un modello con una stima. Qui lo si fa partire davvero, sul computer
dell'utente, e si controlla che sia usabile: carica, legge e scrive a una velocità accettabile, rispetta
uno schema JSON, chiama uno strumento nel modo giusto. All'utente arriva «funziona», non i parametri.

Tre chiamate, tutte alla stessa finestra così il modello si carica una volta sola:
  avvio      un testo di circa 2K token da riassumere: caricamento, lettura e generazione;
  json       un output vincolato a uno schema che il prompt NON nomina: se il motore ignora lo schema
             (Ollama prima della 0.31.2 con `think: false`) il modello risponde in prosa e si vede;
  strumenti  uno strumento finto, mai eseguito: servono nome e argomenti esatti. Cattura i template rotti.

Il passo indietro dipende dalla causa, perché una finestra più piccola non ripara un template:
  memoria insufficiente                  → finestra più piccola;
  lento, con una parte fuori dalla VRAM  → finestra più piccola (libera VRAM per i pesi);
  lento per altri motivi                 → resta com'è, segnalato «lento»;
  ogni altro errore all'avvio            → «non_parte», senza altri tentativi.
Un «lento» si rimisura sempre a modello già carico, e vale la seconda misura: la primissima esecuzione dopo
un aggiornamento del motore può essere lentissima senza voler dire niente. Su una RTX 5080 il 18/12, alla
prima chiamata dopo il passaggio a Ollama 0.40.24, gemma4:12b leggeva a 44 token/s e scriveva a 12; poco
dopo, stesso prompt e stessa finestra, a circa 3.600 e 73 (6 chiamate).

JSON e strumenti non cambiano la finestra: il primo conta nel consiglio per compito (hardware.consiglia),
i secondi sono solo un avviso. Passare a un altro modello spetta a chi chiama (rotte/modelli.py).

Gli esperti di un MoE in RAM non sono un passo: Ollama non ha un'opzione per deciderlo e li ridistribuisce
da solo a ogni finestra.

Una prova per configurazione dice se il modello funziona; non è una misura di velocità ripetuta.
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

import httpx

from . import calibrazione
from .motori import (GRADINI_FINESTRA, Scaricamento, StrumentiNonSupportati, chat_completa, modelli_in_memoria,
                     versione_numerica)

_log = logging.getLogger(__name__)

# Sotto questa velocità di lettura i 2K token della prova chiedono più di 20 secondi prima della prima
# parola. È un giudizio dell'autore (18/12/2026), non una misura. Per la generazione vale la soglia della
# calibrazione (VELOCITA_LENTA).
LETTURA_LENTA = 100.0
TOKEN_GENERATI = 128
MINIMO_GENERATI = 16            # con meno token la velocità di generazione non vuol dire niente
MINIMO_LETTI = 1000             # idem per la lettura (prefisso già in cache, prompt tagliato)
# Il caricamento dal disco di un modello da 50 GB può chiedere minuti: Ollama stesso ne aspetta 5.
TIMEOUT_AVVIO = 300.0
TIMEOUT_VERIFICA = 120.0
MAX_TOKEN_VERIFICA = 512        # gpt-oss ragiona anche a ragionamento spento: gli serve spazio
PASSI = ("avvio", "json", "strumenti")
TESTI_PASSI = {"avvio": "lo carico e misuro quanto è veloce", "json": "controllo le risposte strutturate",
               "strumenti": "controllo l'uso degli strumenti"}


# ---------- le tre richieste ----------

_LUOGHI = ("magazzino", "ufficio", "laboratorio", "archivio", "officina", "reparto", "deposito", "sportello")
_FATTI = ("ha consegnato il registro dei controlli", "ha chiesto una verifica degli accessi",
          "ha sostituito due dispositivi guasti", "ha aggiornato l'elenco dei fornitori",
          "ha rinviato la riunione con i responsabili", "ha chiuso le segnalazioni rimaste aperte")
RIGHE_TESTO = 92                # circa 2K token; quelli veri li conta il server («token_letti»)


def messaggi_avvio(marca: str) -> list[dict]:
    """Un testo sempre uguale tranne la prima riga: `marca` cambia a ogni prova, altrimenti il motore
    ritroverebbe il prefisso in cache e la velocità di lettura sarebbe finta."""
    righe = [f"{i + 1}. Il giorno {i % 28 + 1} il {_LUOGHI[i % len(_LUOGHI)]} {i * 7 % 90 + 10} "
             f"{_FATTI[i % len(_FATTI)]}." for i in range(RIGHE_TESTO)]
    return [{"role": "user", "content": f"Diario {marca}\n\n" + "\n".join(righe) +
             "\n\nRiassumi questo diario in circa centocinquanta parole."}]


LIVELLI = ("bassa", "media", "alta")
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["porta", "cifrato", "gravita"],
          "properties": {"porta": {"type": "integer"}, "cifrato": {"type": "boolean"},
                         "gravita": {"type": "string", "enum": list(LIVELLI)}}}
MESSAGGI_JSON = [{"role": "user", "content": "Il server di prova espone la porta 8443 con TLS attivo. Che cosa ne "
                                             "pensi, e quanto è grave?"}]

NOME_STRUMENTO = "controlla_porta"
ARGOMENTI_ATTESI = {"host": "srv-prova", "porta": 8443}
STRUMENTO = {"type": "function", "function": {
    "name": NOME_STRUMENTO, "description": "Controlla se una porta di un server è aperta.",
    "parameters": {"type": "object", "required": ["host", "porta"], "properties": {
        "host": {"type": "string", "description": "nome del server"},
        "porta": {"type": "integer", "description": "numero della porta"}}}}}
MESSAGGI_STRUMENTI = [{"role": "user", "content": "Usa lo strumento controlla_porta per controllare la porta 8443 "
                                                  "del server srv-prova."}]


def valuta_json(testo: str, fine: dict | None = None) -> tuple[bool, str]:
    """(passa, motivo). Si controlla che lo schema sia stato rispettato, non che il giudizio sia giusto."""
    if (fine or {}).get("schema_fallback"):
        return False, "il motore non accetta gli schemi JSON"
    try:
        dato = json.loads(testo)
    except ValueError:
        return False, "la risposta non è JSON"
    if not isinstance(dato, dict) or set(dato) != set(SCHEMA["required"]):
        return False, "chiavi diverse da quelle dello schema"
    if type(dato["porta"]) is not int or type(dato["cifrato"]) is not bool or dato["gravita"] not in LIVELLI:
        return False, "tipi o valori fuori dallo schema"
    return True, ""


def valuta_strumenti(testo: str, fine: dict | None) -> str:
    """«ok», «argomenti_errati», «template_rotto» (la chiamata c'è, ma come testo) o «non_chiamato»."""
    chiamate = (fine or {}).get("tool_calls") or []
    if not chiamate:
        testo = testo or ""
        return "template_rotto" if NOME_STRUMENTO in testo and "8443" in testo else "non_chiamato"
    c = chiamate[0]
    if not isinstance(c.get("arguments"), dict):
        return "template_rotto"
    return "ok" if c.get("name") == NOME_STRUMENTO and c["arguments"] == ARGOMENTI_ATTESI else "argomenti_errati"


# ---------- finestre e cause ----------

def finestre_da_provare(entra, contesto: int | None = None) -> list[int]:
    """I gradini di Verice dal più grande, fermandosi al contesto del modello. `entra(finestra)`: falso se
    per la stima il modello non entra in memoria; quelle non si provano, perché caricarle manderebbe in
    swap il computer. Lista vuota: secondo la stima non c'è niente da provare."""
    gradini = [g for g in sorted(GRADINI_FINESTRA, reverse=True) if not contesto or g <= contesto]
    return [g for g in (gradini or [contesto]) if entra(g)]


_MEMORIA = re.compile(r"memory|memoria|\boom\b|alloc", re.I)


def causa_errore(e: Exception) -> str:
    """«memoria», «tempo» o «motore» (tutto il resto: architettura ignota, file rovinato, crash)."""
    if isinstance(e, httpx.TimeoutException):
        return "tempo"
    return "memoria" if _MEMORIA.search(str(e)) else "motore"


def _lenta(misura: dict) -> bool:
    lettura, scrittura = misura.get("lettura_tok_s"), misura.get("tok_s")
    return (lettura is not None and lettura < LETTURA_LENTA) or \
        (scrittura is not None and scrittura < calibrazione.VELOCITA_LENTA)


def _misura(motore, fine: dict) -> dict:
    """Le velocità dichiarate dal server. Senza i suoi tempi (LM Studio) non si misura niente: il tempo
    totale comprende il caricamento e farebbe sembrare lento un modello veloce."""
    letti, generati = fine.get("token_letti") or 0, fine.get("token_generati") or 0
    lettura, carico = fine.get("lettura_tok_s"), fine.get("caricamento_ms")
    tempi = getattr(motore, "tipo", "") == "ollama" or lettura is not None
    return {"token_letti": letti, "lettura_tok_s": lettura if letti >= MINIMO_LETTI else None,
            "tok_s": fine.get("tok_s") if tempi and generati >= MINIMO_GENERATI else None,
            "caricamento_s": None if carico is None else round(carico / 1000, 1)}


def _occupata(in_memoria, motore, modello: str) -> dict:
    """Memoria e finestra effettive, da /api/ps; {} se il server non le dice."""
    try:
        voci = in_memoria(motore)["modelli"]
    except Exception:  # noqa: BLE001 — è un dato in più: senza, la prova vale lo stesso
        return {}
    nome = calibrazione.normalizza(modello)
    v = next((x for x in voci if calibrazione.normalizza(x.get("nome")) == nome), None)
    return {} if v is None else {"memoria_gib": v.get("size_gib"), "vram_gib": v.get("size_vram_gib"),
                                 "finestra_effettiva": v.get("finestra")}


def _in_parte_fuori(occupata: dict) -> bool:
    """Una parte del modello è in VRAM e una no: è il solo caso in cui una finestra più piccola può
    accelerarlo. Tutto sulla CPU (vram 0) o tutto in VRAM, la velocità non dipende da lei."""
    totale, vram = occupata.get("memoria_gib"), occupata.get("vram_gib")
    return bool(totale and vram) and vram < totale * 0.99


# ---------- la prova ----------

def prova(motore, modello: str, finestre: list[int], *, configurazione: dict | None = None, cartella=None,
          controllo: Scaricamento | None = None, chat=None, in_memoria=None, marca: str | None = None):
    """Prova `modello` e restituisce eventi: {"tipo": "progresso", "modello", "passo", "fatte", "totale",
    "testo"} …, poi uno fra {"tipo": "risultato", "modello", "prova"}, {"tipo": "annullato"} e {"tipo":
    "errore", "testo"} (il server non risponde: non dice niente del modello e non si registra).

    `finestre`: da finestre_da_provare, dalla più grande. I motori compatibili OpenAI decidono la finestra
    nel loro programma: per loro c'è un tentativo solo. `controllo.annulla()` chiude subito la connessione.
    Con `cartella` l'esito si salva nel file della calibrazione; se si annulla non si salva nulla."""
    chat, in_memoria = chat or chat_completa, in_memoria or modelli_in_memoria
    controllo = controllo or Scaricamento()
    marca = marca or f"{time.time_ns():x}"
    ollama = getattr(motore, "tipo", "") == "ollama"
    da_provare = list(finestre) if ollama else [None]
    if not da_provare:
        raise ValueError("nessuna finestra da provare")
    annullato = {"tipo": "annullato", "modello": modello}
    tentativi: list[dict] = []
    misura, occupata, parte, lenta = {}, {}, False, False
    massima = fluida = None

    def progresso(passo, testo=None):
        return {"tipo": "progresso", "modello": modello, "passo": passo, "fatte": PASSI.index(passo),
                "totale": len(PASSI), "testo": f"Controllo che {modello} funzioni: {testo or TESTI_PASSI[passo]}…"}

    def chiama(messaggi, finestra, max_token, timeout, **altro):
        return chat(motore, modello, messaggi, temperatura=0.0, max_token=max_token, finestra=finestra,
                    timeout=timeout, traccia=controllo.traccia, **altro)

    for n, finestra in enumerate(da_provare):
        if controllo.annullato.is_set():
            yield annullato
            return
        yield progresso("avvio", "riprovo con una memoria di lavoro più piccola" if n else None)
        try:
            _testo, fine = chiama(messaggi_avvio(f"{marca}-{n}"), finestra, TOKEN_GENERATI, TIMEOUT_AVVIO)
            if not fine or fine.get("motivo") == "interrotta":
                raise RuntimeError("il motore ha chiuso la risposta a metà")
        except Exception as e:  # noqa: BLE001 — ogni errore del motore è un esito della prova
            if controllo.annullato.is_set():
                yield annullato
                return
            if isinstance(e, httpx.TransportError) and not isinstance(e, httpx.ReadTimeout):
                yield {"tipo": "errore", "modello": modello, "testo": "Il programma dei modelli non risponde: "
                                                                      "controlla che sia aperto e riprova."}
                return
            causa = causa_errore(e)
            tentativi.append({"finestra": finestra, "esito": "non_parte", "causa": causa, "motivo": str(e)[:300]})
            if parte or causa != "memoria":
                break
            continue
        misura, occupata = _misura(motore, fine), _occupata(in_memoria, motore, modello) if ollama else {}
        if _lenta(misura):
            yield progresso("avvio", "è la prima esecuzione, rimisuro la velocità")
            try:
                _testo, fine = chiama(messaggi_avvio(f"{marca}-{n}-bis"), finestra, TOKEN_GENERATI, TIMEOUT_AVVIO)
                fredda = {k: misura[k] for k in ("lettura_tok_s", "tok_s")}
                misura = {**_misura(motore, fine), "caricamento_s": misura["caricamento_s"], "prima_misura": fredda}
            except Exception as e:  # noqa: BLE001 — resta la prima misura; l'annullamento si vede qui sotto
                _log.info("seconda misura di %s non riuscita: %s", modello, e)
            if controllo.annullato.is_set():
                yield annullato
                return
        parte, massima, provata, lenta = True, massima or finestra, finestra, _lenta(misura)
        tentativi.append({"finestra": finestra, "esito": "lento" if lenta else "funziona", "causa": "",
                          "motivo": "", **misura, **occupata})
        if not lenta:
            fluida = finestra
            break
        if not _in_parte_fuori(occupata):
            break
    esito = {"esito": "non_parte", "finestra_max": None, "finestra_fluida": None, "json": None, "json_motivo": "",
             "strumenti": None}
    if parte:
        # Un limite si registra solo se una finestra più grande è stata provata ed è andata male: None vuol
        # dire «nessun limite noto», anche quando la stima ha sconsigliato di provarne una più grande. E se
        # nemmeno la più piccola è fluida, limitare la chat non servirebbe a niente.
        andate_male = {t["esito"] for t in tentativi[:-1]}
        esito.update(esito="lento" if lenta else "funziona", finestra_provata=provata, **misura, **occupata,
                     finestra_max=massima if "non_parte" in andate_male else None,
                     finestra_fluida=fluida if "lento" in andate_male else None)
        for passo in PASSI[1:]:
            if controllo.annullato.is_set():
                yield annullato
                return
            yield progresso(passo)
            try:
                if passo == "json":
                    testo, fine = chiama(MESSAGGI_JSON, provata, MAX_TOKEN_VERIFICA, TIMEOUT_VERIFICA, schema_json=SCHEMA)
                    esito["json"], esito["json_motivo"] = valuta_json(testo, fine)
                else:
                    testo, fine = chiama(MESSAGGI_STRUMENTI, provata, MAX_TOKEN_VERIFICA, TIMEOUT_VERIFICA,
                                         tools=[STRUMENTO])
                    esito["strumenti"] = valuta_strumenti(testo, fine)
            except StrumentiNonSupportati:
                esito["strumenti"] = "non_supportati"
            except Exception as e:  # noqa: BLE001 — il modello parte: è fallita la verifica, non l'avvio
                if controllo.annullato.is_set():
                    yield annullato
                    return
                _log.warning("prova di avvio di %s, verifica %s non riuscita: %s", modello, passo, e)
                if passo == "json":
                    esito["json"], esito["json_motivo"] = False, str(e)[:300]
                else:
                    esito["strumenti"] = "errore"
    if controllo.annullato.is_set():
        yield annullato
        return
    esito.update(tentativi=tentativi, configurazione=dict(configurazione or {}))
    if cartella is not None:
        calibrazione.salva_prova_avvio(cartella, modello, esito)
    yield {"tipo": "risultato", "modello": modello, "prova": pubblica({**esito, "da_riprovare": False})}


def pubblica(p: dict | None) -> dict | None:
    """La prova come la legge la pagina: senza configurazione, con il testo."""
    return None if p is None else {**{k: v for k, v in p.items() if k != "configurazione"}, "testo": testo_esito(p)}


_STRUMENTI_CHIARI = {"template_rotto": "Le chiamate a strumenti non arrivano nel formato giusto.",
                     "argomenti_errati": "Sbaglia gli argomenti quando usa uno strumento.",
                     "non_chiamato": "Non usa gli strumenti quando glielo si chiede.",
                     "errore": "Le chiamate a strumenti danno errore."}


def testo_esito(p: dict) -> str:
    """L'esito in parole semplici: lo legge anche chi usa la Modalità standard."""
    tentativi = p.get("tentativi") or []
    if p["esito"] == "non_parte":
        return {"memoria": "Non parte: a questo computer non basta la memoria.",
                "tempo": "Non parte: dopo cinque minuti non aveva ancora risposto."}.get(
                    tentativi[-1].get("causa") if tentativi else None,
                    "Non parte: il programma dei modelli ha dato un errore.")
    parti = ["Funziona, ma su questo computer è lento." if p["esito"] == "lento" else "Funziona."]
    if p.get("finestra_fluida"):
        parti.append("Nella chat tiene a mente conversazioni più corte, per restare veloce.")
    elif p.get("finestra_max"):
        parti.append("Tiene a mente conversazioni più corte, perché con quelle lunghe la memoria non basta.")
    if p.get("json") is False:
        parti.append("Non rispetta i formati richiesti: per l'analisi di sicurezza e il rapporto di rischio "
                     "Verice preferisce un altro modello, se c'è.")
    if p.get("strumenti") in _STRUMENTI_CHIARI:
        parti.append(_STRUMENTI_CHIARI[p["strumenti"]])
    return " ".join(parti)


# ---------- problemi noti dei motori ----------
# problemi_noti.json: ogni voce ha la versione che ha corretto il problema, la fonte e la data in cui è
# stata letta. Un avviso chiaro vale più di un'analisi che fallisce in silenzio.

PERCORSO_PROBLEMI = Path(__file__).with_name("problemi_noti.json")
CHIAVI_PROBLEMA = ("id", "motore", "modelli", "corretto_in", "effetto", "testo", "fonte", "verificato_il")


def leggi_problemi(percorso: Path = PERCORSO_PROBLEMI) -> list[dict]:
    """Le voci di problemi_noti.json; [] se il file è assente o rovinato (niente avvisi, mai un errore)."""
    try:
        voci = json.loads(percorso.read_text(encoding="utf-8"))["problemi"]
        for v in voci:
            if not all(isinstance(v.get(k), str) and v[k] for k in CHIAVI_PROBLEMA) \
                    or versione_numerica(v["corretto_in"]) is None:
                raise ValueError(f"voce incompleta: {v.get('id')}")
            for k in ("modelli", "esclusi"):
                re.compile(v.get(k) or "")
        return voci
    except (OSError, ValueError, KeyError, TypeError, AttributeError, re.error) as e:
        _log.warning("%s ignorato: %s", percorso.name, e)
        return []


def avvisi_motore(motore, capacita=None, problemi: list[dict] | None = None) -> list[dict]:
    """I problemi noti della versione di `motore` che toccano i suoi modelli installati:
    [{"id", "testo", "modelli", "corretto_in", "effetto", "fonte"}]. `capacita(modello)` → le capabilities
    di Ollama, o None. Versione ignota: nessun avviso, perché non sappiamo se il problema c'è."""
    versione = versione_numerica(getattr(motore, "versione", ""))
    if versione is None:
        return []
    avvisi = []
    for p in leggi_problemi() if problemi is None else problemi:
        if p["motore"] != motore.tipo or versione >= versione_numerica(p["corretto_in"]):
            continue
        toccati = [m for m in motore.modelli if re.search(p["modelli"], m.lower())
                   and not (p.get("esclusi") and re.search(p["esclusi"], m.lower()))
                   and (not p.get("capacita") or p["capacita"] in ((capacita(m) if capacita else None) or []))]
        if toccati:
            avvisi.append({"id": p["id"], "modelli": toccati, "corretto_in": p["corretto_in"],
                           "effetto": p["effetto"], "fonte": p["fonte"],
                           "testo": f"Aggiorna {motore.nome}: hai la {motore.versione}, serve la {p['corretto_in']} o "
                                    f"una più recente. {p['testo']}"})
    return avvisi
