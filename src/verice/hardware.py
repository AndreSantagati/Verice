"""
Il computer dell'utente: rilevamento dei componenti, fascia, modelli consigliati per compito.

Perché: l'obiettivo di Verice è far rendere modelli piccoli su hardware comune. Le fasce
le ha fissate l'autore il 5/12/2026:
  T1  portatile, ~16 GB di RAM, nessuna GPU dedicata (il modello gira sulla CPU);
  T2  GPU dedicata da ~8 GB;
  T3  GPU da ≥ 14 GB o memoria unificata ≥ 24 GB (le macchine su cui Verice è misurato).
Il consiglio usa solo misure registrate nel repo (EVIDENZE, con file e numero di
esecuzioni) e dichiara «stimato» tutto il resto: un consiglio non misurato non deve
sembrare misurato.

Solo libreria standard e comandi di sistema già presenti (nvidia-smi, sysctl): niente
psutil, Verice resta a tre dipendenze. Ogni sonda ha un timeout breve e, se fallisce,
lascia il campo vuoto invece di inventare.
"""
import copy
import json
import math
import os
import platform
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

GIB = 2 ** 30
RISERVA_SISTEMA_GIB = 4.0    # RAM lasciata a sistema, browser e Verice (stima, non misurata)
# VRAM che il modello non può usare: schermo, driver e margine di Ollama. Misurato il 5/12
# sulla RTX 5080 che regge anche lo schermo: a riposo 1,1-1,3 GiB occupati; il 26B-A4B QAT a
# num_ctx 32768 (14,7 GiB) è stato messo 12,1 GiB sulla GPU e il resto sulla CPU. Con 0,8 lo
# davamo «gpu»; 1,5 lo fa risultare «mista», com'è davvero. Una GPU senza schermo ne usa meno.
RISERVA_VRAM_GIB = 1.5
VRAM_DEDICATA_MIN_GIB = 3.5  # sotto, la GPU non conta (integrate e schede vecchie)

# Memoria occupata a num_ctx 32768, letta da `ollama ps` (misurata, Ollama 0.40.15, 5/12/2026).
# Per i modelli assenti si stima dal file. Il 12b misurato (7,6) sta sotto il peso attuale del suo
# file più la cache: i tag della libreria cambiano, la misura no. Per questo memoria_modello non
# scende mai sotto il pavimento fisico (_pavimento_memoria), nemmeno con una misura in tabella.
MEMORIA_MISURATA_GIB = {
    "gemma4:e4b": 8.5,
    "gemma4:12b": 7.6,
}

# Due tipi di voce. Le prime sono misure di lavori completi fatte durante lo sviluppo (contate dai file di
# risultato, non pubblicati). «esecuzioni» = quante prove indipendenti: una sola non basta a concludere, e il
# consiglio lo dice. «riuscita», solo da 3 esecuzioni in su: se il modello ha fatto il lavoro. La legge
# scripts/genera_catalogo.py: una misura riuscita ferma un posto nelle preferenze, una fallita impedisce di
# salirci per i benchmark. Le altre, con «prova»: «banco», sono i voti delle prove lunghe sul banco di
# riferimento (BANCO_RIFERIMENTO, in fondo alla lista): non hanno «riuscita», non fermano posti nel catalogo e
# non fanno scrivere «misurato», perché un voto nelle prove non dice che il modello ha completato un lavoro.
EVIDENZE = [
    {"compito": "rapporto", "modello": "gemma4:26b-a4b-it-qat", "dove": "GPU 16 GB (RTX 5080)", "fascia": "T3",
     "esito": "a001 8/8 criteri v4, 442 s; a002 8/8, 497 s; a003 8/8, 403 s", "esecuzioni": 3, "riuscita": True,
     "fonte": "misura locale del 4/12/2026 (prova Windows), file di risultato non pubblicato"},
    {"compito": "rapporto", "modello": "gemma4:26b-a4b-it-qat", "dove": "Mac M5 Pro 24 GB", "fascia": "T3",
     "esito": "a001 7/8 criteri v4, 623 s", "esecuzioni": 1, "fonte": "misura locale del 4/12/2026 (prova Mac), file di risultato non pubblicato"},
    {"compito": "rapporto", "modello": "gemma4:e4b", "dove": "GPU 16 GB (RTX 5080)", "fascia": "T3",
     "esito": "a001 7/8 criteri v4, 320 s, 4 elementi su 7 del 26B", "esecuzioni": 1,
     "fonte": "misura locale del 5/12/2026, file di risultato non pubblicato"},
    {"compito": "rapporto", "modello": "gemma4:12b", "dove": "GPU 16 GB (RTX 5080)", "fascia": "T3",
     "esito": "a001 7/8 criteri v4, 671 s", "esecuzioni": 1,
     "fonte": "misura locale del 5/12/2026, file di risultato non pubblicato"},
    # T1 emulata: solo CPU, 8 thread di un 9950X3D (più veloce di un portatile: tempi ottimistici).
    {"compito": "rapporto", "modello": "gemma4:e4b", "dove": "solo CPU, 8 thread (T1 emulata)", "fascia": "T1",
     "esito": "a001 6/8 criteri v4, 3285 s, 4 righe, regia «verificato»", "esecuzioni": 1,
     "fonte": "misura locale del 5/12/2026, file di risultato non pubblicato"},
    {"compito": "rapporto", "modello": "gemma4:26b-a4b-it-qat", "dove": "solo CPU, 8 thread (T1 emulata), 14,1 GiB",
     "fascia": "T1",
     "esito": "a001 7/8 criteri v4, 12 righe, 5511 s: tetto di 5400 s del banco A, sezioni in prosa tagliate",
     "esecuzioni": 1,
     "fonte": "misura locale del 5/12/2026, file di risultato non pubblicato"},
    {"compito": "rapporto", "modello": "gemma4:26b-a4b-it-qat", "dove": "GPU limitata a 7,1 GiB (15 strati su 30), T2 emulata",
     "fascia": "T2", "esito": "a001 7/8 criteri v4, 12 righe, 112/112 citazioni, 1184 s", "esecuzioni": 1,
     "fonte": "misura locale del 5/12/2026, file di risultato non pubblicato"},
    {"compito": "codice", "modello": "gemma4:26b-a4b-it-qat", "dove": "GPU 16 GB (RTX 5080)", "fascia": "T3",
     "esito": "banco B b004, best-of-3: 21, 0 e 15 test nascosti su 25; b005-b008 (5/12): nessun compito risolto",
     "esecuzioni": 3, "riuscita": False,
     "fonte": "misura locale, 3-5/12/2026, file di risultato non pubblicati"},
]

# Banco di riferimento (scripts/banco_riferimento.py): prove lunghe su 3 varianti per modello, file pubblicati in
# docs/misure/riferimento/. Voti copiati dal riassunto: (mediana, minimo, massimo) da 0 a 100. Un test li
# ricalcola dal JSON. Entrano solo i modelli con 3 esecuzioni valide. «impronta»: inizio del digest dei pesi
# misurati; un modello installato con pesi diversi non eredita i voti.
BANCO_RIFERIMENTO = [
    {"fonte": "docs/misure/riferimento/2026-12-21_win-rtx5080-64gb.md", "dove": "GPU 16 GB (RTX 5080)",
     "dove_breve": "GPU 16 GB", "fascia": "T3", "data": "21/12/2026", "motore": "Ollama 0.40.25", "esecuzioni": 3,
     "modelli": {
         "qwen3.5:4b": {"impronta": "d8b0f5e9760c", "documento_16k": (46, 33.5, 71),
                        "documento_32k": (25.5, 25, 50), "strumenti": (95, 50, 95)},
         "qwen3.5:9b": {"impronta": "56671c2ab938", "documento_16k": (54.5, 46, 62.5),
                        "documento_32k": (62.5, 29.5, 62.5), "strumenti": (100, 60, 100)},
         "gemma4:12b": {"impronta": "4eb23ef187e2", "documento_16k": (71, 42, 71),
                        "documento_32k": (46, 42, 46), "strumenti": (100, 100, 100)},
         "gemma4:26b-a4b-it-qat": {"impronta": "2dd70431afed", "documento_16k": (50, 46, 75),
                                   "documento_32k": (62.5, 37.5, 62.5), "strumenti": (50, 45, 95)},
         "qwen4:35b-a3b-q4_K_M": {"impronta": "2590105c1e3f", "documento_16k": (71, 54.5, 83.5),
                                  "documento_32k": (54.5, 54.5, 83.5), "strumenti": (100, 100, 100)},
     }},
]
# La prova del banco che somiglia a ciascun compito: la stessa scelta di calibrazione.PESI_LUNGHI e COMPITI_32K
# (il Rapporto lavora a 32K, il codice conta sugli strumenti, gli altri sul documento a 16K). Un test lo controlla.
_PROVA_BANCO = {"rapporto": "documento_32k", "codice": "strumenti", "chat": "documento_16k",
                "sicurezza_analisi": "documento_16k", "sicurezza_report": "documento_16k"}
_NOMI_PROVA_BANCO = {"documento_16k": "documento lungo 16K", "documento_32k": "documento lungo 32K",
                     "strumenti": "più passi con strumenti"}


def _num_it(x: float) -> str:
    """46 → «46», 62.5 → «62,5»."""
    return f"{x:g}".replace(".", ",")


def _voci_banco() -> list[dict]:
    voci = []
    for banco in BANCO_RIFERIMENTO:
        for modello, voti in banco["modelli"].items():
            for compito, prova in _PROVA_BANCO.items():
                mediana, minimo, massimo = voti[prova]
                voci.append({"prova": "banco", "compito": compito, "modello": modello, "dove": banco["dove"],
                             "dove_breve": banco["dove_breve"], "fascia": banco["fascia"], "prova_lunga": prova,
                             "voto": mediana, "minimo": minimo, "massimo": massimo,
                             "esecuzioni": banco["esecuzioni"], "impronta": voti["impronta"],
                             "esito": f"{_NOMI_PROVA_BANCO[prova]}: {_num_it(mediana)} su 100 "
                                      f"(da {_num_it(minimo)} a {_num_it(massimo)})",
                             "fonte": banco["fonte"]})
    return voci


EVIDENZE += _voci_banco()

# ---------- catalogo dichiarativo (catalogo_modelli.json) ----------
# Modelli proponibili, preferenze per compito e download per fascia stanno in un file JSON:
# aggiungere una famiglia non richiede di toccare il codice. Le preferenze derivano dalle
# EVIDENZE dove ci sono; dove non ci sono sono un giudizio, e il consiglio lo marca «non
# misurato». Sulla CPU conta la velocità: sonda del 5/12 (Ryzen 9 9950X3D, 8 thread, Ollama,
# num_ctx 32768, una chiamata ciascuno, misurata) e4b 107 token/s letti e 10,5 generati, 12b
# 48 e 5,4: per questo e4b apre PREFERENZE_CPU.
PERCORSO_CATALOGO = Path(__file__).with_name("catalogo_modelli.json")
FASCE_CATALOGO = ("T0", "T1", "T2", "T3")
# sicurezza_analisi: JSON rigido, revisione dei finding, giudice; sicurezza_report: sintesi
# tecnica ancorata ai fatti (8/12). Le loro preferenze sono un giudizio, non misurato.
COMPITI_CATALOGO = ("rapporto", "codice", "chat", "sicurezza_analisi", "sicurezza_report")


class ErroreCatalogo(ValueError):
    """catalogo_modelli.json non conforme."""


def _testo_catalogo(voce: dict, chiave: str, massimo: int, dove: str) -> None:
    v = voce.get(chiave)
    if not isinstance(v, str) or not v.strip() or len(v) > massimo:
        raise ErroreCatalogo(f"{dove}: «{chiave}» dev'essere un testo di 1-{massimo} caratteri")


def _prefisso_valido(x) -> bool:
    return (isinstance(x, str) and len(x) >= 2 and x == x.strip()
            and not any(ord(c) < 32 or ord(c) == 127 for c in x))


def valida_catalogo(dati) -> dict:
    """Il catalogo se è conforme, altrimenti ErroreCatalogo con il primo problema."""
    from .motori import nome_modello_valido      # import qui: motori non dipende da hardware
    if not isinstance(dati, dict) or type(dati.get("versione")) is not int or dati.get("versione") != 1:
        raise ErroreCatalogo("serve un oggetto con «versione»: 1")
    modelli = dati.get("modelli")
    if not isinstance(modelli, list) or not modelli:
        raise ErroreCatalogo("«modelli» dev'essere una lista non vuota")
    visti = set()
    for i, m in enumerate(modelli):
        dove = f"modelli[{i}]"
        if not isinstance(m, dict):
            raise ErroreCatalogo(f"{dove}: dev'essere un oggetto")
        if not nome_modello_valido(m.get("tag")):
            raise ErroreCatalogo(f"{dove}: «tag» non è un nome di modello Ollama valido")
        if m["tag"] in visti:
            raise ErroreCatalogo(f"{dove}: tag ripetuto {m['tag']}")
        visti.add(m["tag"])
        pref = m.get("prefisso")
        if not _prefisso_valido(pref) or not m["tag"].startswith(pref):
            raise ErroreCatalogo(f"{dove}: «prefisso» dev'essere l'inizio del tag")
        _testo_catalogo(m, "famiglia", 40, dove)
        _testo_catalogo(m, "nome", 40, dove)
        _testo_catalogo(m, "descrizione", 300, dove)
        gb = m.get("dimensione_gb")
        if not isinstance(gb, (int, float)) or isinstance(gb, bool) or not 0 < gb < 500:
            raise ErroreCatalogo(f"{dove}: «dimensione_gb» dev'essere un numero fra 0 e 500")
        ruoli = m.get("ruoli", [])
        if not isinstance(ruoli, list) or not all(isinstance(x, str) and x for x in ruoli):
            raise ErroreCatalogo(f"{dove}: «ruoli» dev'essere una lista di testi")
        if not isinstance(m.get("misto_ammesso_interattivo", False), bool):
            raise ErroreCatalogo(f"{dove}: «misto_ammesso_interattivo» dev'essere true o false")
        info = m.get("info_kv")
        if info is not None and not (isinstance(info, dict) and isinstance(info.get("general.architecture"), str)
                                     and info["general.architecture"].strip()):
            raise ErroreCatalogo(f"{dove}: «info_kv» dev'essere null o un oggetto con general.architecture")
    for chiave in ("preferenze", "preferenze_cpu"):
        pref = dati.get(chiave)
        if not isinstance(pref, dict) or set(pref) != set(COMPITI_CATALOGO):
            raise ErroreCatalogo(f"«{chiave}» deve avere esattamente i compiti {', '.join(COMPITI_CATALOGO)}")
        for compito, elenco in pref.items():
            if not isinstance(elenco, list) or not elenco or not all(_prefisso_valido(x) for x in elenco):
                raise ErroreCatalogo(f"«{chiave}.{compito}» dev'essere una lista non vuota di prefissi")
    fasce = dati.get("download_per_fascia")
    if not isinstance(fasce, dict) or set(fasce) != set(FASCE_CATALOGO):
        raise ErroreCatalogo(f"«download_per_fascia» deve avere esattamente le fasce {', '.join(FASCE_CATALOGO)}")
    for fascia_, elenco in fasce.items():
        if not isinstance(elenco, list) or not elenco or any(not isinstance(x, str) or x not in visti for x in elenco):
            raise ErroreCatalogo(f"«download_per_fascia.{fascia_}»: lista non vuota di tag del catalogo")
        for tag in elenco:
            # Il motivo compare nella scheda della Modalità standard: parole semplici, niente gergo.
            voce = next(m for m in modelli if m["tag"] == tag)
            _testo_catalogo(voce, "motivo", 160, f"modello {tag} (proposto per {fascia_})")
    return dati


def carica_catalogo(percorso: Path = PERCORSO_CATALOGO) -> dict:
    try:
        dati = json.loads(Path(percorso).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ErroreCatalogo(f"{percorso}: {e}") from e
    return valida_catalogo(dati)


# Il catalogo viaggia con il codice: se è rotto, Verice non parte e lo dice (i test lo coprono).
CATALOGO = carica_catalogo()
PREFERENZE = {c: list(CATALOGO["preferenze"][c]) for c in COMPITI_CATALOGO}
PREFERENZE_CPU = {c: list(CATALOGO["preferenze_cpu"][c]) for c in COMPITI_CATALOGO}

# ---------- catalogo effettivo: incluso, aggiornato (opt-in) e personalizzato dall'utente ----------
# File nella cartella dati. Nessuno dei due è obbligatorio; nessuno dei due si legge dalla rete qui:
# catalogo_cache.json lo scrive solo catalogo_remoto.py, su richiesta esplicita dell'utente.
NOME_CATALOGO_CACHE = "catalogo_cache.json"
NOME_CATALOGO_UTENTE = "catalogo_utente.json"
CHIAVI_CATALOGO_UTENTE = ("versione", "commento", "modelli", "preferenze", "preferenze_cpu", "download_per_fascia")
MASSIMO_MODELLI_CATALOGO = 100       # tetti per i cataloghi che non vengono dal repo (utente, rete)
MASSIMO_PREFERENZE_COMPITO = 30
MAX_STRATI_KV = 1024                 # tetto realistico ai block_count dei metadati KV
MASSIMO_FONTI_BENCHMARK = 40


def _numero(v, minimo: float, massimo: float) -> bool:
    """Un numero vero e finito in [minimo, massimo]: json.loads accetta anche NaN e Infinity."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and minimo <= v <= massimo


def _testo_breve(v, massimo: int) -> bool:
    return isinstance(v, str) and bool(v.strip()) and len(v) <= massimo and not any(ord(c) < 32 or ord(c) == 127 for c in v)


def _data_iso(v) -> bool:
    if not _testo_breve(v, 40):
        return False
    try:
        datetime.fromisoformat(v)
        return True
    except ValueError:
        return False


def _fonte_valida(f, chiave_nome: str = "nome") -> bool:
    """{"nome"|"fonte": testo, "url"?: https, "letta_il"?: data}: testo mostrato, mai un link da aprire."""
    return (isinstance(f, dict) and _testo_breve(f.get(chiave_nome), 160)
            and ("url" not in f or (_testo_breve(f["url"], 300) and f["url"].startswith("https://")))
            and ("letta_il" not in f or _data_iso(f["letta_il"])))


def _valida_benchmark(b, dove: str) -> None:
    """«benchmark» di un modello: punteggi 0-100 per compito, confidenza e misure con la loro fonte."""
    guasto = lambda cosa: ErroreCatalogo(f"{dove}: «benchmark» non valido ({cosa})")
    if not isinstance(b, dict):
        raise guasto("dev'essere un oggetto")
    punteggi = b.get("punteggi", {})
    if not isinstance(punteggi, dict) or not set(punteggi) <= set(COMPITI_CATALOGO) \
            or not all(_numero(v, 0, 100) for v in punteggi.values()):
        raise guasto("punteggi: numeri fra 0 e 100 per i compiti del catalogo")
    if "confidenza" in b and not _numero(b["confidenza"], 0, 1):
        raise guasto("confidenza: numero fra 0 e 1")
    misure = b.get("misure", {})
    if not isinstance(misure, dict) or len(misure) > MASSIMO_FONTI_BENCHMARK \
            or not all(_testo_breve(k, 60) and _fonte_valida(v, "fonte") and _numero(v.get("valore"), -1e6, 1e6)
                       for k, v in misure.items()):
        raise guasto("misure: ognuna con «valore» numerico e «fonte»")


def _valida_campi_opzionali(dati: dict) -> None:
    """I campi che scrive scripts/genera_catalogo.py. Tutti facoltativi: un catalogo di prima, o
    quello di un utente, resta valido senza; se ci sono, devono essere quello che dicono."""
    if "aggiornato_il" in dati and not _data_iso(dati["aggiornato_il"]):
        raise ErroreCatalogo("«aggiornato_il» dev'essere una data ISO (AAAA-MM-GG)")
    fonti = dati.get("fonti_benchmark", [])
    if not isinstance(fonti, list) or len(fonti) > MASSIMO_FONTI_BENCHMARK or not all(_fonte_valida(f) for f in fonti):
        raise ErroreCatalogo(f"«fonti_benchmark» dev'essere una lista di al massimo {MASSIMO_FONTI_BENCHMARK} "
                             "oggetti con «nome» ed eventuale «url» https")
    for i, m in enumerate(dati["modelli"]):
        dove = f"modelli[{i}]"
        if "fascia_minima" in m and m["fascia_minima"] not in FASCE_CATALOGO:
            raise ErroreCatalogo(f"{dove}: «fascia_minima» dev'essere una fra {', '.join(FASCE_CATALOGO)}")
        for chiave in ("parametri_b", "parametri_attivi_b"):
            if chiave in m and not _numero(m[chiave], 0.01, 5000):
                raise ErroreCatalogo(f"{dove}: «{chiave}» dev'essere un numero fra 0,01 e 5000 (miliardi)")
        if "parametri_attivi_b" in m and m["parametri_attivi_b"] > m.get("parametri_b", math.inf):
            raise ErroreCatalogo(f"{dove}: «parametri_attivi_b» non può superare «parametri_b»")
        if "benchmark" in m:
            _valida_benchmark(m["benchmark"], dove)


def valida_catalogo_esteso(dati) -> dict:
    """valida_catalogo più i tetti di quantità e i campi facoltativi del catalogo generato: per i
    cataloghi che non viaggiano con il codice e per quello che scripts/genera_catalogo.py scrive."""
    valida_catalogo(dati)
    _valida_campi_opzionali(dati)
    if len(dati["modelli"]) > MASSIMO_MODELLI_CATALOGO:
        raise ErroreCatalogo(f"«modelli»: al massimo {MASSIMO_MODELLI_CATALOGO}")
    for i, m in enumerate(dati["modelli"]):
        info = m.get("info_kv")
        if isinstance(info, dict):
            arch = info["general.architecture"]
            bc = info.get(f"{arch}.block_count")
            if bc is not None and (not isinstance(bc, int) or isinstance(bc, bool) or not 1 <= bc <= MAX_STRATI_KV):
                raise ErroreCatalogo(f"modelli[{i}]: «{arch}.block_count» dev'essere un intero fra 1 e {MAX_STRATI_KV}")
    for chiave in ("preferenze", "preferenze_cpu"):
        for compito, elenco in dati[chiave].items():
            if len(elenco) > MASSIMO_PREFERENZE_COMPITO:
                raise ErroreCatalogo(f"«{chiave}.{compito}»: al massimo {MASSIMO_PREFERENZE_COMPITO} voci")
            if any(len(x) > 120 for x in elenco):
                raise ErroreCatalogo(f"«{chiave}.{compito}»: prefissi di al massimo 120 caratteri")
    return dati


def unisci_catalogo_utente(base: dict, utente) -> tuple[dict, frozenset]:
    """(catalogo unito, compiti con ordine personalizzato). `utente` è il contenuto di
    catalogo_utente.json: tutte le chiavi facoltative tranne «versione»: 1.
    - «modelli»: voci complete come nel catalogo; stesso tag = sostituisce, altrimenti si aggiunge;
    - «preferenze», «preferenze_cpu», «download_per_fascia»: per compito (o fascia) l'elenco
      sostituisce quello del catalogo; i compiti non nominati restano come sono.
    Il risultato si valida per intero: un errore rifiuta tutto il file (ErroreCatalogo), mai a metà."""
    if not isinstance(utente, dict) or type(utente.get("versione")) is not int or utente.get("versione") != 1:
        raise ErroreCatalogo("serve un oggetto con «versione»: 1")
    ignote = sorted(set(utente) - set(CHIAVI_CATALOGO_UTENTE))
    if ignote:
        raise ErroreCatalogo(f"chiavi non previste: {', '.join(ignote)} (ammesse: {', '.join(CHIAVI_CATALOGO_UTENTE)})")
    unito = copy.deepcopy(base)
    modelli = utente.get("modelli", [])
    if not isinstance(modelli, list) or len(modelli) > MASSIMO_MODELLI_CATALOGO:
        raise ErroreCatalogo(f"«modelli» dev'essere una lista di al massimo {MASSIMO_MODELLI_CATALOGO} voci")
    for i, m in enumerate(modelli):
        if not isinstance(m, dict):
            raise ErroreCatalogo(f"modelli[{i}]: dev'essere un oggetto")
        pos = next((j for j, x in enumerate(unito["modelli"]) if x["tag"] == m.get("tag")), None)
        if pos is None:
            unito["modelli"].append(copy.deepcopy(m))
        else:
            unito["modelli"][pos] = copy.deepcopy(m)
    ammesse = {"preferenze": COMPITI_CATALOGO, "preferenze_cpu": COMPITI_CATALOGO, "download_per_fascia": FASCE_CATALOGO}
    for chiave, chiavi_ok in ammesse.items():
        voci = utente.get(chiave, {})
        if not isinstance(voci, dict) or not set(voci) <= set(chiavi_ok):
            raise ErroreCatalogo(f"«{chiave}» dev'essere un oggetto con chiavi fra {', '.join(chiavi_ok)}")
        for k, elenco in voci.items():
            unito[chiave][k] = copy.deepcopy(elenco)
    valida_catalogo_esteso(unito)
    return unito, frozenset(utente.get("preferenze", {}))


def _leggi_json(percorso: Path, tetto: int = 1024 * 1024):
    if percorso.stat().st_size > tetto:
        raise ErroreCatalogo(f"file più grande di {tetto // 1024} KB")
    return json.loads(percorso.read_text(encoding="utf-8"))


def catalogo_effettivo(cartella: Path | None, incluso: dict | None = None,
                       percorso_incluso: Path = PERCORSO_CATALOGO) -> dict:
    """Il catalogo con cui instradare, senza rete: legge solo file locali della cartella dati.

    1. base: catalogo_cache.json (scaricato su richiesta dall'utente, vedi catalogo_remoto) se è
       valido e più recente del catalogo incluso nel codice, altrimenti quello incluso: un
       aggiornamento di Verice porta un catalogo nuovo che una cache vecchia non deve coprire;
    2. sopra, catalogo_utente.json se c'è ed è valido.
    Un file rotto si ignora con un avviso chiaro (mai un errore): si torna al passo precedente.
    {"cat": preparato, "origine": "incluso"|"aggiornato", "aggiornato_il", "url", "utente": bool,
     "compiti_personalizzati": [...], "avvisi": [...]}"""
    base = incluso if incluso is not None else CATALOGO
    esito = {"origine": "incluso", "aggiornato_il": None, "url": None, "utente": False,
             "compiti_personalizzati": [], "avvisi": []}
    personalizzati = frozenset()
    if cartella is not None:
        cache = Path(cartella) / NOME_CATALOGO_CACHE
        if cache.is_file():
            try:
                dati = _leggi_json(cache)
                if not isinstance(dati, dict):
                    raise ErroreCatalogo("serve un oggetto")
                catalogo = valida_catalogo_esteso(dati.get("catalogo"))
                try:
                    piu_vecchia = cache.stat().st_mtime < Path(percorso_incluso).stat().st_mtime
                except OSError:
                    piu_vecchia = False
                if piu_vecchia:
                    esito["avvisi"].append("Il catalogo scaricato è più vecchio di quello incluso in questa versione "
                                           "di Verice: uso quello incluso. Ricontrolla gli aggiornamenti.")
                else:
                    base = catalogo
                    esito.update(origine="aggiornato", aggiornato_il=dati.get("scaricato"), url=dati.get("url"))
            except (OSError, ValueError) as e:      # ErroreCatalogo è un ValueError
                esito["avvisi"].append(f"{NOME_CATALOGO_CACHE} ignorato (uso il catalogo incluso): {e}")
        utente = Path(cartella) / NOME_CATALOGO_UTENTE
        if utente.is_file():
            try:
                base, personalizzati = unisci_catalogo_utente(base, _leggi_json(utente))
                esito.update(utente=True, compiti_personalizzati=sorted(personalizzati))
            except (OSError, ValueError) as e:
                esito["avvisi"].append(f"{NOME_CATALOGO_UTENTE} ignorato: {e}")
    esito["cat"] = prepara_catalogo(base, personalizzati)
    return esito
NOMI_COMPITI = {"chat": "Chat", "rapporto": "Rapporto sui documenti", "codice": "Codice",
                "sicurezza_analisi": "Analisi di sicurezza", "sicurezza_report": "Rapporto di sicurezza"}

_INTEGRATE = re.compile(r"\b(UHD|Iris|Intel\(R\) Graphics|Radeon\(TM\) Graphics|Radeon Graphics|"
                        r"Microsoft Basic|Virtual|Parsec|Meta Virtual)\b", re.I)


# Dove stanno i comandi quando il PATH è ridotto: un .command lanciato dal Finder o un'app
# grafica su macOS spesso non ha /usr/sbin, e senza sysctl un Mac da 24 GB sembrerebbe
# senza RAM (budget GPU 0, ogni modello «non entra»).
PERCORSI_NOTI = {"sysctl": ("/usr/sbin/sysctl", "/sbin/sysctl"), "launchctl": ("/bin/launchctl",),
                 "nvidia-smi": ("/usr/bin/nvidia-smi",), "rocm-smi": ("/opt/rocm/bin/rocm-smi",),
                 "systemctl": ("/usr/bin/systemctl", "/bin/systemctl"),
                 "vm_stat": ("/usr/bin/vm_stat",)}


def _eseguibile(nome: str) -> str | None:
    return shutil.which(nome) or next((p for p in PERCORSI_NOTI.get(nome, ()) if os.path.isfile(p)), None)


def _esegui(comando: list[str], timeout: float = 4.0) -> str:
    eseguibile = _eseguibile(comando[0])
    if not eseguibile:
        return ""
    try:
        p = subprocess.run([eseguibile, *comando[1:]], capture_output=True, text=True, timeout=timeout)
        return p.stdout if p.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


# Docker fuori dal PATH: lanciando Verice dal Finder (.command) o da un'app grafica su macOS il
# PATH è ridotto a /usr/bin:/bin:/usr/sbin:/sbin; su Linux snap e Rancher Desktop mettono il
# comando dove una sessione non interattiva può non guardare.
PERCORSI_DOCKER = {
    "Darwin": ("/usr/local/bin/docker", "/opt/homebrew/bin/docker", "~/.orbstack/bin/docker", "~/.rd/bin/docker",
               "/Applications/Docker.app/Contents/Resources/bin/docker"),
    "Linux": ("/usr/bin/docker", "/usr/local/bin/docker", "/snap/bin/docker", "~/.rd/bin/docker"),
}


def trova_docker(sistema: str | None = None, which=shutil.which, eseguibile=None) -> str | None:
    """Il percorso assoluto del comando docker: dal PATH, altrimenti dai percorsi standard del
    sistema (macOS: Docker Desktop, Homebrew, OrbStack, Rancher Desktop; Linux: pacchetti,
    snap, Rancher Desktop). None se non c'è. Non tocca il PATH: lo scheletro e i vestiti lo
    chiamano con il percorso trovato."""
    trovato = which("docker")
    if trovato:
        return trovato
    eseguibile = eseguibile or (lambda q: os.path.isfile(q) and os.access(q, os.X_OK))
    percorsi = (os.path.expanduser(q) for q in PERCORSI_DOCKER.get(sistema or platform.system(), ()))
    return next((q for q in percorsi if eseguibile(q)), None)


def assicura_docker_nel_path(sistema: str | None = None, which=shutil.which, eseguibile=None) -> str | None:
    """Mette in testa al PATH del processo la cartella di docker, se docker c'è solo in un
    percorso standard. La chiama SOLO lo scheletro, una volta all'avvio (server.crea_app): la
    sandbox del Programmatore (vestiti/codice/sandbox.py) lancia «docker» per nome, e Docker
    Desktop cerca nella stessa cartella i suoi programmi di supporto (credenziali). Restituisce
    il percorso di docker o None."""
    percorso = trova_docker(sistema, which, eseguibile)
    if percorso and not which("docker"):
        cartella = os.path.dirname(percorso)
        if cartella not in os.environ.get("PATH", "").split(os.pathsep):
            os.environ["PATH"] = cartella + os.pathsep + os.environ.get("PATH", "")
    return percorso


def _leggi(percorso) -> str:
    try:
        return Path(percorso).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# ---------- sonde per sistema ----------

def _ram_windows() -> tuple[float | None, float | None]:
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    s = MEMORYSTATUSEX()
    s.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
        return None, None
    return s.ullTotalPhys / GIB, s.ullAvailPhys / GIB


def _ram_linux(meminfo: str) -> tuple[float | None, float | None]:
    valori = dict(re.findall(r"^(\w+):\s+(\d+) kB", meminfo, re.M))
    tot, lib = valori.get("MemTotal"), valori.get("MemAvailable")
    return (int(tot) * 1024 / GIB if tot else None), (int(lib) * 1024 / GIB if lib else None)


def _cpu_windows() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
    except OSError:
        return ""


def _gpu_windows_registro() -> list[dict]:
    """Schede video dal registro: qwMemorySize è a 64 bit, a differenza di AdapterRAM
    di WMI che si ferma a 4 GiB."""
    gpu = []
    try:
        import winreg
        classe = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, classe) as radice:
            for i in range(64):
                try:
                    sotto = winreg.EnumKey(radice, i)
                except OSError:
                    break
                if not sotto.isdigit():
                    continue
                try:
                    with winreg.OpenKey(radice, sotto) as k:
                        nome = str(winreg.QueryValueEx(k, "DriverDesc")[0])
                        try:
                            vram = int(winreg.QueryValueEx(k, "HardwareInformation.qwMemorySize")[0]) / GIB
                        except OSError:
                            vram = None
                        gpu.append({"nome": nome, "vram_gib": vram, "vram_libera_gib": None, "fonte": "registro"})
                except OSError:
                    continue
    except OSError:
        pass
    return gpu


def _pdh_contatore_gpu_windows(percorso_contatore: str) -> dict[str, int] | None:
    """Interroga un contatore Windows PDH GPU Adapter Memory via ctypes (pdh.dll, nomi inglesi
    indipendenti dalla lingua di Windows, nessun sottoprocesso e nessun contesto CUDA).
    Restituisce {istanza_luid: byte} oppure None se non disponibile."""
    if platform.system() != "Windows":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        pdh = ctypes.windll.pdh
        PDH_FMT_LARGE = 0x00000400
        PDH_MORE_DATA = 0x800007D2

        class _PDH_FMT_COUNTERVALUE(ctypes.Structure):
            _fields_ = [("CStatus", wintypes.DWORD), ("largeValue", ctypes.c_longlong)]

        class _PDH_FMT_COUNTERVALUE_ITEM_W(ctypes.Structure):
            _fields_ = [("szName", wintypes.LPCWSTR), ("FmtValue", _PDH_FMT_COUNTERVALUE)]

        pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(wintypes.HANDLE)]
        pdh.PdhOpenQueryW.restype = wintypes.LONG
        pdh.PdhAddEnglishCounterW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(wintypes.HANDLE)]
        pdh.PdhAddEnglishCounterW.restype = wintypes.LONG
        pdh.PdhCollectQueryData.argtypes = [wintypes.HANDLE]
        pdh.PdhCollectQueryData.restype = wintypes.LONG
        pdh.PdhGetFormattedCounterArrayW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        pdh.PdhGetFormattedCounterArrayW.restype = wintypes.LONG
        pdh.PdhCloseQuery.argtypes = [wintypes.HANDLE]
        pdh.PdhCloseQuery.restype = wintypes.LONG

        q = wintypes.HANDLE()
        c = wintypes.HANDLE()
        if pdh.PdhOpenQueryW(None, None, ctypes.byref(q)) != 0:
            return None
        try:
            if pdh.PdhAddEnglishCounterW(q, percorso_contatore, None, ctypes.byref(c)) != 0:
                return None
            if pdh.PdhCollectQueryData(q) != 0:
                return None
            buf_size = wintypes.DWORD(0)
            item_count = wintypes.DWORD(0)
            rc = pdh.PdhGetFormattedCounterArrayW(c, PDH_FMT_LARGE, ctypes.byref(buf_size), ctypes.byref(item_count), None)
            if (rc & 0xFFFFFFFF) != PDH_MORE_DATA or buf_size.value == 0:
                return None
            buf = (ctypes.c_byte * buf_size.value)()
            if pdh.PdhGetFormattedCounterArrayW(c, PDH_FMT_LARGE, ctypes.byref(buf_size), ctypes.byref(item_count), buf) != 0:
                return None
            items = ctypes.cast(buf, ctypes.POINTER(_PDH_FMT_COUNTERVALUE_ITEM_W))
            out: dict[str, int] = {}
            for i in range(item_count.value):
                nome = items[i].szName or f"gpu_{i}"
                val = int(items[i].FmtValue.largeValue)
                if val >= 0:
                    out[nome] = val
            return out
        finally:
            pdh.PdhCloseQuery(q)
    except Exception:  # noqa: BLE001 — Windows PDH non disponibile o driver senza contatori GPU
        return None


def memoria_gpu_condivisa_windows(interroga=None) -> dict | None:
    """Istantanea della memoria GPU WDDM su Windows (Shared Usage vs Dedicated Usage per adattatore).

    Serve a smascherare lo spill silenzioso in Shared GPU Memory su PCIe (NVIDIA CUDA System Memory
    Fallback), che i runtime utente come `ollama ps` segnalano ancora come «100% GPU» mentre la
    velocità crolla fino a 10×. Restituisce None fuori da Windows o se i contatori PDH mancano."""
    fn = interroga or _pdh_contatore_gpu_windows
    condivisa = fn(r"\GPU Adapter Memory(*)\Shared Usage")
    dedicata = fn(r"\GPU Adapter Memory(*)\Dedicated Usage")
    if not condivisa and not dedicata:
        return None
    condivisa = condivisa or {}
    dedicata = dedicata or {}
    chiavi = sorted(set(condivisa) | set(dedicata))
    per_adattatore = {}
    for k in chiavi:
        per_adattatore[k] = {
            "shared_gib": round(condivisa.get(k, 0) / GIB, 3),
            "dedicated_gib": round(dedicata.get(k, 0) / GIB, 3),
        }
    tot_shared = sum(v["shared_gib"] for v in per_adattatore.values())
    tot_ded = sum(v["dedicated_gib"] for v in per_adattatore.values())
    # L'adattatore con più memoria dedicata è quasi sempre la dGPU su cui gira il modello.
    primario = max(per_adattatore, key=lambda k: (per_adattatore[k]["dedicated_gib"], per_adattatore[k]["shared_gib"]))
    return {
        "fonte": "pdh_wddm",
        "primario": primario,
        "shared_gib": round(per_adattatore[primario]["shared_gib"], 3),
        "dedicated_gib": round(per_adattatore[primario]["dedicated_gib"], 3),
        "shared_totale_gib": round(tot_shared, 3),
        "dedicated_totale_gib": round(tot_ded, 3),
        "per_adattatore": per_adattatore,
    }


SOGLIA_SPILL_WDDM_DELTA_GIB = 0.5
SOGLIA_SPILL_WDDM_ASSOLUTA_GIB = 2.0


def controlla_spill_wddm(prima: dict | None, dopo: dict | None, *,
                         vram_totale_gib: float | None = None,
                         soglia_delta_gib: float = SOGLIA_SPILL_WDDM_DELTA_GIB,
                         soglia_assoluta_gib: float = SOGLIA_SPILL_WDDM_ASSOLUTA_GIB) -> dict:
    """Valuta se fra due istantanee WDDM (o sull'istantanea `dopo`) è avvenuto paging silenzioso
    in Shared GPU Memory di Windows. Funzione pura e deterministica."""
    if not dopo:
        return {"rilevato": False, "spill": False, "delta_shared_gib": None,
                "shared_gib": None, "dedicated_gib": None, "avviso": None}
    prim = dopo.get("primario")
    per_dopo = dopo.get("per_adattatore") or {}
    per_prima = (prima or {}).get("per_adattatore") or {}
    if prim and prim in per_dopo:
        sh_dopo = float(per_dopo[prim].get("shared_gib", 0.0))
        ded_dopo = float(per_dopo[prim].get("dedicated_gib", 0.0))
        sh_prima = float(per_prima[prim].get("shared_gib", 0.0)) if prim in per_prima else None
    else:
        sh_dopo = float(dopo.get("shared_gib", 0.0))
        ded_dopo = float(dopo.get("dedicated_gib", 0.0))
        sh_prima = float(prima.get("shared_gib", 0.0)) if prima and "shared_gib" in prima else None

    delta = round(sh_dopo - sh_prima, 3) if sh_prima is not None else None
    vram_satura = bool(vram_totale_gib and vram_totale_gib > 0 and ded_dopo >= vram_totale_gib * 0.88)
    spill_delta = delta is not None and delta >= soglia_delta_gib
    spill_assoluto = sh_dopo >= soglia_assoluta_gib and (vram_satura or delta is None)
    spill = bool(spill_delta or spill_assoluto)
    avviso = None
    if spill:
        pezzo_delta = f" (+{delta:.2f} GiB durante la chiamata)" if delta is not None and delta > 0 else ""
        avviso = (f"Possibile spill silenzioso WDDM in memoria di sistema: Shared GPU Memory a "
                  f"{sh_dopo:.2f} GiB{pezzo_delta} (VRAM dedicata {ded_dopo:.2f} GiB). "
                  f"Riduci la finestra (num_ctx), usa KV q8_0 o scegli un modello più leggero.")
    return {"rilevato": True, "spill": spill, "delta_shared_gib": delta,
            "shared_gib": round(sh_dopo, 3), "dedicated_gib": round(ded_dopo, 3), "avviso": avviso}


def regime_esecuzione(hw: dict) -> dict:
    """Biforcazione topologica per fascia hardware: separa GPU dedicate/unificate (dove conviene il
    fan-out parallelo su prefisso condiviso e DCCD) da macchine solo-CPU (dove le chiamate vanno
    tenute atomiche a batch 1 per non saturare la banda DDR)."""
    if hw.get("memoria_unificata"):
        mem = memoria_gpu(hw)
        par = 4 if mem >= 20.0 else (2 if mem >= 12.0 else 1)
        return {"regime": "unificata", "parallelo_consigliato": par,
                "max_chiamate_atomiche": None, "dccd_consigliato": mem >= 12.0}
    g = gpu_dedicata(hw)
    if g is not None:
        vram = float(g.get("vram_gib") or 0.0)
        par = 8 if vram >= 13.5 else (4 if vram >= 7.5 else 2)
        return {"regime": "dgpu", "parallelo_consigliato": par,
                "max_chiamate_atomiche": None, "dccd_consigliato": True}
    return {"regime": "cpu", "parallelo_consigliato": 1,
            "max_chiamate_atomiche": 3, "dccd_consigliato": False}


def _gpu_nvidia(testo: str) -> list[dict]:
    gpu = []
    for riga in testo.strip().splitlines():
        parti = [p.strip() for p in riga.split(",")]
        if len(parti) >= 3:
            try:
                gpu.append({"nome": parti[0], "vram_gib": float(parti[1]) / 1024,
                            "vram_libera_gib": float(parti[2]) / 1024, "fonte": "nvidia-smi"})
            except ValueError:
                continue
    return gpu


def _gpu_amd_linux(radice: Path = Path("/sys/class/drm")) -> list[dict]:
    """GPU AMD dal driver amdgpu (sysfs, senza comandi esterni); se sysfs non dice niente,
    `rocm-smi` quando c'è. Nessuna delle due: lista vuota, si resta sulla CPU."""
    gpu = []
    for f in sorted(radice.glob("card[0-9]*/device/mem_info_vram_total")):
        try:
            tot = int(_leggi(f).strip()) / GIB
        except ValueError:
            continue
        try:
            libera = tot - int(_leggi(f.parent / "mem_info_vram_used").strip()) / GIB
        except ValueError:
            libera = None
        nome = _leggi(f.parent / "product_name").strip() or "GPU AMD (amdgpu)"
        gpu.append({"nome": nome, "vram_gib": tot, "vram_libera_gib": libera, "fonte": "sysfs"})
    return gpu or _gpu_rocm_smi(_esegui(["rocm-smi", "--showmeminfo", "vram", "--json"]))


def _gpu_rocm_smi(testo: str) -> list[dict]:
    """`rocm-smi --showmeminfo vram --json`: {"card0": {"VRAM Total Memory (B)": "…", …}}."""
    try:
        dati = json.loads(testo) if testo.strip() else {}
    except ValueError:
        return []
    gpu = []
    for scheda, valori in sorted(dati.items()) if isinstance(dati, dict) else []:
        if not isinstance(valori, dict):
            continue
        try:
            tot = int(valori.get("VRAM Total Memory (B)", "")) / GIB
        except ValueError:
            continue
        try:
            libera = tot - int(valori.get("VRAM Total Used Memory (B)", "")) / GIB
        except ValueError:
            libera = None
        gpu.append({"nome": f"GPU AMD ({scheda})", "vram_gib": tot, "vram_libera_gib": libera, "fonte": "rocm-smi"})
    return gpu


def _cpu_linux(cpuinfo: str) -> str:
    """Nome della CPU da /proc/cpuinfo: x86 ha «model name»; molte ARM «Hardware» o «Model»."""
    for chiave in ("model name", "Hardware", "Model", "Processor", "cpu model"):
        m = re.search(rf"^{chiave}\s*:\s*(.+)$", cpuinfo, re.M)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return platform.processor() or platform.machine()


def _ram_libera_mac(testo: str) -> float | None:
    """GiB disponibili da `vm_stat`: pagine free + inactive + speculative × dimensione della pagina
    (16384 byte su Apple Silicon, 4096 sui Mac Intel, scritta nella prima riga). None se illeggibile."""
    pagina = re.search(r"page size of (\d+) bytes", testo)
    valori = dict(re.findall(r"^Pages (free|inactive|speculative):\s+(\d+)\.?\s*$", testo, re.M))
    if not pagina or "free" not in valori:
        return None
    pagine = sum(int(valori.get(k, 0)) for k in ("free", "inactive", "speculative"))
    return pagine * int(pagina.group(1)) / GIB


def _sysctl(nome: str) -> str:
    return _esegui(["sysctl", "-n", nome], timeout=2.0).strip()


def _apple_silicon() -> bool:
    """Vero anche con un Python x86_64 sotto Rosetta, che dichiara «x86_64» in platform.machine()."""
    return platform.machine() == "arm64" or _sysctl("hw.optional.arm64") == "1"


def _limite_gpu_mac(ram_gib: float | None) -> float | None:
    """Tetto della memoria GPU impostato a mano (`sysctl iogpu.wired_limit_mb`, prima di macOS 14
    `debug.iogpu.wired_limit`), in GiB; None se è 0 (= default di macOS) o non leggibile."""
    for chiave in ("iogpu.wired_limit_mb", "debug.iogpu.wired_limit"):
        valore = _sysctl(chiave)
        if valore.isdigit() and int(valore) > 0:
            gib = int(valore) / 1024
            return min(gib, ram_gib) if ram_gib else gib
    return None


def ram_libera(sistema: str | None = None) -> float | None:
    """GiB di RAM disponibili in questo momento, o None. Solo la memoria: `rileva` cerca anche le
    schede video e costa molto di più, ma chi propone un modello al primo avvio deve sapere quanta
    RAM c'è adesso, non quanta ce n'era quando Verice è partito."""
    sistema = sistema or platform.system()
    if sistema == "Windows":
        return _ram_windows()[1]
    if sistema == "Darwin":
        return _ram_libera_mac(_esegui(["vm_stat"], timeout=2.0))
    return _ram_linux(_leggi("/proc/meminfo"))[1]


def rileva() -> dict:
    """Componenti del computer. I campi che una sonda non riesce a leggere restano None."""
    sistema = platform.system()
    hw = {"sistema": sistema, "versione_sistema": platform.release(), "architettura": platform.machine(),
          "cpu": "", "thread": os.cpu_count(), "ram_gib": None, "ram_libera_gib": None,
          "gpu": [], "memoria_unificata": False, "disco_libero_gib": None}
    if sistema == "Windows":
        hw["ram_gib"], hw["ram_libera_gib"] = _ram_windows()
        hw["cpu"] = _cpu_windows()
    elif sistema == "Darwin":
        memsize = _sysctl("hw.memsize")
        hw["ram_gib"] = int(memsize) / GIB if memsize.isdigit() else None
        hw["cpu"] = _sysctl("machdep.cpu.brand_string")
        hw["ram_libera_gib"] = _ram_libera_mac(_esegui(["vm_stat"], timeout=2.0))
        if _apple_silicon():
            # Apple Silicon: CPU e GPU (Metal) condividono la stessa memoria. Un Mac Intel resta
            # sulla CPU: Ollama non usa Metal sulle GPU dei Mac Intel.
            hw["architettura"] = "arm64"
            hw["memoria_unificata"] = True
            hw["acceleratore"] = "Metal"
            limite = _limite_gpu_mac(hw["ram_gib"])
            hw["memoria_gpu_gib"] = limite if limite else (budget_unificata(hw["ram_gib"]) if hw["ram_gib"] else None)
            hw["memoria_gpu_fonte"] = ("iogpu.wired_limit_mb (impostato a mano)" if limite else
                                       "stima del limite di default di macOS")
            hw["gpu"].append({"nome": f"GPU {hw['cpu'] or 'Apple Silicon'} (memoria unificata, Metal)",
                              "vram_gib": None, "vram_libera_gib": None, "fonte": "sysctl"})
    else:
        hw["ram_gib"], hw["ram_libera_gib"] = _ram_linux(_leggi("/proc/meminfo"))
        hw["cpu"] = _cpu_linux(_leggi("/proc/cpuinfo"))
    nvidia = _gpu_nvidia(_esegui(["nvidia-smi", "--query-gpu=name,memory.total,memory.free",
                                   "--format=csv,noheader,nounits"])) if sistema != "Darwin" else []
    hw["gpu"].extend(nvidia)
    if sistema == "Windows":
        # Le NVIDIA già lette da nvidia-smi (con la VRAM libera) non si ripetono.
        nomi = {g["nome"] for g in nvidia}
        hw["gpu"].extend(g for g in _gpu_windows_registro() if g["nome"] not in nomi)
    elif sistema == "Linux":
        hw["gpu"].extend(_gpu_amd_linux())
    try:
        hw["disco_libero_gib"] = shutil.disk_usage(Path.home()).free / GIB
    except OSError:
        pass
    return hw


# ---------- fascia e adattamento ----------

def gpu_dedicata(hw: dict) -> dict | None:
    """La GPU dedicata con più VRAM, o None. Le integrate e quelle sotto 3,5 GiB non contano."""
    candidate = [g for g in hw.get("gpu", []) if g.get("vram_gib") and g["vram_gib"] >= VRAM_DEDICATA_MIN_GIB
                 and not _INTEGRATE.search(g.get("nome", ""))]
    return max(candidate, key=lambda g: g["vram_gib"], default=None)


RISERVA_UNIFICATA_MAX_GIB = 12.0  # cuscinetto massimo per macOS, browser, IDE e Docker (stima, non misurata)


def budget_unificata(ram_gib: float) -> float:
    """Memoria che macOS concede alla GPU di default: circa 2/3 fino a 32 GiB, 3/4 sopra (stima
    del limite `recommendedMaxWorkingSetSize` di Metal, che Ollama usa come tetto; non misurata
    su ogni Mac: per un Mac da 24 GB sono ~16 GiB). Un `iogpu.wired_limit_mb` impostato a mano
    la sostituisce (vedi `memoria_gpu`)."""
    return ram_gib * (0.67 if ram_gib <= 32 else 0.75)


def memoria_gpu(hw: dict) -> float:
    """GiB che la GPU può usare su un Mac a memoria unificata: il tetto letto da `rileva`
    (iogpu.wired_limit_mb se impostato, altrimenti la stima di default), o la stima dalla RAM."""
    if hw.get("memoria_gpu_gib"):
        return hw["memoria_gpu_gib"]
    return budget_unificata(hw.get("ram_gib") or 0.0)


def budget_unificata_interattivo(hw: dict) -> float:
    """Budget comodo su Mac a memoria unificata per compiti interattivi (chat, codice, sicurezza):
    lascia al sistema operativo e alle app di lavoro un cuscinetto (40% sotto i 16 GiB per non
    bloccare i 4B su 8 GB, poi 45% fino a un massimo di RISERVA_UNIFICATA_MAX_GIB = 12 GiB), senza
    superare il tetto Metal (`memoria_gpu`)."""
    metal = memoria_gpu(hw)
    ram = hw.get("ram_gib") or 0.0
    if not ram:
        return metal
    riserva = min(RISERVA_UNIFICATA_MAX_GIB, ram * (0.40 if ram < 16.0 else 0.45))
    return min(metal, max(0.0, ram - riserva))


def vram_utile(hw: dict) -> float | None:
    """GiB di VRAM che i modelli possono usare sulla GPU dedicata (integrate escluse, vedi
    gpu_dedicata), tolta la riserva; None senza GPU dedicata o su un Mac a memoria unificata."""
    g = None if hw.get("memoria_unificata") else gpu_dedicata(hw)
    return max(0.0, g["vram_gib"] - RISERVA_VRAM_GIB) if g else None


def ram_utile(hw: dict) -> float | None:
    """GiB di RAM per i modelli, tolta la riserva per sistema e programmi; mai negativa. None se
    la RAM non è nota."""
    ram = hw.get("ram_gib")
    return max(0.0, ram - RISERVA_SISTEMA_GIB) if ram else None


def soglie_memoria(hw: dict) -> dict:
    """Le soglie che la pagina disegna accanto ai modelli, calcolate qui e non nel JavaScript:
    «gpu_gib» è la memoria concessa a Metal su un Mac a memoria unificata o la VRAM utile della
    GPU dedicata (None senza), «ram_utile_gib» la RAM utile, «budget_memoria_gib» quello di
    budget_memoria (0 = non si sa), «budget_interattivo_gib» quello interattivo."""
    unificata = bool(hw.get("memoria_unificata"))
    gpu = (memoria_gpu(hw) or None) if unificata else vram_utile(hw)
    tondo = lambda x: None if x is None else round(x, 2)
    return {"memoria_unificata": unificata, "gpu_gib": tondo(gpu),
            "vram_utile_gib": tondo(vram_utile(hw)), "ram_utile_gib": tondo(ram_utile(hw)),
            "budget_memoria_gib": tondo(budget_memoria(hw)),
            "budget_interattivo_gib": tondo(budget_memoria(hw, interattivo=True))}


def budget_memoria(hw: dict, *, interattivo: bool = False) -> float:
    """GiB che i modelli caricati possono occupare tutti insieme senza finire, in parte, dove
    rallentano: la memoria concessa a Metal su un Mac (o `budget_unificata_interattivo` se
    `interattivo=True`), la VRAM utile con una GPU dedicata, la RAM utile senza. 0 = non si sa."""
    if hw.get("memoria_unificata"):
        return budget_unificata_interattivo(hw) if interattivo else memoria_gpu(hw)
    vram = vram_utile(hw)
    if vram is not None:
        return vram
    return ram_utile(hw) or 0.0


def keep_alive_predefinito(hw: dict) -> str:
    """Dopo quanto tempo di inattività Ollama libera la memoria, se l'utente non sceglie: 2 minuti
    con memoria stretta (Mac a memoria unificata fino a 24 GiB, fasce T0-T2), altrimenti 5 (il
    default di Ollama). Giudizio, non misura: su queste macchine un modello fermo in memoria
    toglie spazio a tutto il resto (browser, Docker)."""
    if hw.get("memoria_unificata") and (hw.get("ram_gib") or 0.0) <= 24.0:
        return "2m"
    return "2m" if fascia(hw)["codice"] in ("T0", "T1", "T2") else "5m"


def fascia(hw: dict) -> dict:
    ram = hw.get("ram_gib") or 0.0
    g = gpu_dedicata(hw)
    if hw.get("memoria_unificata"):
        # Sotto 14 GiB (Mac da 8 GB) come per i PC: T0. Con ~5,4 GiB concessi alla GPU l'e4b
        # di T1 (7,8 GiB stimati a 8k) non entrerebbe; T0 ripiega su un modello che entra.
        codice = "T3" if ram >= 23 else ("T2" if ram >= 15 else ("T1" if ram >= 14 else "T0"))
        acc = f"memoria unificata {ram:.0f} GiB, ~{memoria_gpu(hw):.0f} GiB alla GPU"
    elif g and g["vram_gib"] >= 13.5:
        codice, acc = "T3", f"GPU {g['nome']} {g['vram_gib']:.0f} GiB"
    elif g and g["vram_gib"] >= 5.5:
        codice, acc = "T2", f"GPU {g['nome']} {g['vram_gib']:.0f} GiB"
    elif ram >= 14:
        codice, acc = "T1", "nessuna GPU dedicata utilizzabile: i modelli girano sulla CPU"
    else:
        codice, acc = "T0", "meno di 16 GB di RAM e nessuna GPU dedicata: solo modelli molto piccoli"
    descrizioni = {"T0": "sotto la fascia minima", "T1": "portatile senza GPU dedicata",
                   "T2": "GPU da circa 8 GB", "T3": "GPU da 16 GB o Mac da 24 GB"}
    return {"codice": codice, "nome": descrizioni[codice], "dettaglio": acc}


FINESTRA_STIMA = 32768
SOVRACCARICO_GIB = 0.3      # buffer di calcolo del server (stima)
# Lo stesso buffer quando gli esperti stanno in RAM: llama.cpp prevede 450 MiB per il 26B-A4B a 8k e 16k
# (log di Ollama 0.40.21, 8-10/12, RTX 5080), arrotondati. Un solo modello: per gli altri è una stima.
SOVRACCARICO_MOE_GIB = 0.5
# Quota della RAM utile che gli esperti possono occupare (fissata dall'autore, non misurata): sono letti
# a ogni token e, se il sistema li sposta su disco, la velocità crolla.
QUOTA_RAM_ESPERTI = 0.70

# Byte per valore della cache KV rispetto a f16, dai formati a blocchi di llama.cpp/GGML:
# q8_0 = 32 valori in 34 byte (scala f16 + 32 int8), q4_0 = 32 valori in 18 byte.
# Rapporti di formato, non misure di memoria su Ollama.
FATTORI_KV = {"f16": 1.0, "q8_0": 34 / 64, "q4_0": 18 / 64}

# Finestra tipica di ciascun compito, quella con cui si valuta se il modello entra:
# la chat parte da 8k (motori.GRADINI_FINESTRA), il Programmatore da 16k e il rapporto
# usa sempre 32k (vestiti/grc/rapporto.py, FINESTRA). Sono i num_ctx dei manifest.
# I due compiti di sicurezza: 16k, il num_ctx dei manifest di Vulnerability Scanner e Penetration Tester.
CONTESTO_COMPITO = {"chat": 8192, "codice": 16384, "rapporto": 32768, "sicurezza_analisi": 16384,
                    "sicurezza_report": 16384}
# Compiti interattivi: una risposta in parte sulla CPU si aspetta a ogni messaggio, quindi
# un modello tutto in VRAM batte, a qualunque posto nelle PREFERENZE, uno «misto». Il
# rapporto è un lavoro lungo in cui la qualità conta più del tempo: lì il misto va bene.
COMPITI_SOLO_VRAM_PRIMA = ("chat", "codice", "sicurezza_analisi", "sicurezza_report")
# Eccezione decisa dall'autore il 7/12 («misto_ammesso_interattivo» nel catalogo): i MoE con
# pochi parametri attivi per token valgono come «in VRAM» anche quando girano misti. Il
# 26B-A4B a 8k e 16k con cache q8_0 sta all'85% sulla GPU (ollama ps, 7/12, RTX 5080). Velocità
# a 8k dai log di Ollama del 10-11/12 (uso reale, non un banco): mediana 115 token/s su 55 risposte,
# contro 71 su 34 del 12b tutto in VRAM. Da ripetere in condizioni controllate.
# La stima lo dà «mista» (15,05 GiB a 8k q8_0 contro 14,4 utili su 16 GiB; ollama ps 11/12:
# 15 GB, 15%/85% CPU/GPU): l'eccezione agisce solo in _ammesso. Finché il 26B apriva le
# PREFERENZE di chat e codice vinceva su ogni scheda interattiva; dall'11/12 apre solo il
# rapporto, e l'eccezione conta solo se gli specialisti in VRAM che lo precedono mancano.
MOE_POCHI_ATTIVI = tuple(m["prefisso"] for m in CATALOGO["modelli"] if m.get("misto_ammesso_interattivo"))

# Modelli scaricabili (tag esatti) e, per fascia, in ordine: il primo che gira è quello da
# proporre; averne installato uno qualsiasi (o una sua variante) basta a non proporre nulla.
def _voce_download(m: dict) -> dict:
    return {"nome": m["nome"], "famiglia": m["famiglia"], "descrizione": m["descrizione"],
            "ruoli": list(m.get("ruoli", [])), "byte": int(round(m["dimensione_gb"] * 1e9)),
            "motivo": m.get("motivo", ""), "info": m.get("info_kv") or {},
            # Facoltativi (catalogo generato): None in un catalogo che non li ha.
            "fascia_minima": m.get("fascia_minima"), "parametri_b": m.get("parametri_b"),
            "parametri_attivi_b": m.get("parametri_attivi_b"), "benchmark": m.get("benchmark")}


CATALOGO_DOWNLOAD = {m["tag"]: _voce_download(m) for m in CATALOGO["modelli"]}
CONSIGLIATI_FASCIA = {f: list(CATALOGO["download_per_fascia"][f]) for f in FASCE_CATALOGO}


def prepara_catalogo(dati: dict, personalizzati=frozenset()) -> dict:
    """Le strutture derivate di un catalogo valido, come le costanti del modulo qui sopra."""
    return {"modelli": dati["modelli"], "aggiornato_il": dati.get("aggiornato_il"),
            "preferenze": {c: list(dati["preferenze"][c]) for c in COMPITI_CATALOGO},
            "preferenze_cpu": {c: list(dati["preferenze_cpu"][c]) for c in COMPITI_CATALOGO},
            "moe": tuple(m["prefisso"] for m in dati["modelli"] if m.get("misto_ammesso_interattivo")),
            "download": {m["tag"]: _voce_download(m) for m in dati["modelli"]},
            "consigliati": {f: list(dati["download_per_fascia"][f]) for f in FASCE_CATALOGO},
            "personalizzati": frozenset(personalizzati)}


def _cat(cat: dict | None) -> dict:
    """Il catalogo da usare: quello passato, altrimenti le costanti del modulo (lette qui, non
    copiate all'import, così chi le sostituisce nei test viene rispettato)."""
    if cat is not None:
        return cat
    return {"modelli": CATALOGO["modelli"], "aggiornato_il": CATALOGO.get("aggiornato_il"), "preferenze": PREFERENZE, "preferenze_cpu": PREFERENZE_CPU,
            "moe": MOE_POCHI_ATTIVI, "download": CATALOGO_DOWNLOAD, "consigliati": CONSIGLIATI_FASCIA,
            "personalizzati": frozenset()}

def _vero(valore: str | None) -> bool:
    # Come strconv.ParseBool di Go, che Ollama usa per le sue variabili booleane.
    return (valore or "").strip() in ("1", "t", "T", "true", "TRUE", "True")


VARIABILI_KV = ("OLLAMA_FLASH_ATTENTION", "OLLAMA_KV_CACHE_TYPE")


def _env_launchctl() -> dict:
    """macOS: l'app di Ollama nella barra dei menu legge le variabili da launchctl, non dal
    terminale da cui parte Verice."""
    out = {}
    for nome in VARIABILI_KV:
        valore = _esegui(["launchctl", "getenv", nome], timeout=2.0).strip()
        if valore:
            out[nome] = valore
    return out


def _variabili_kv_da_environment(testo: str) -> dict:
    """VARIABILI_KV dalla riga «Environment=…» di `systemctl show`.

    Prima shlex, che capisce le virgolette; se un'ALTRA variabile ha un apostrofo o una virgoletta
    non chiusa shlex fallisce sull'intera riga, e allora si estraggono solo le due variabili che
    servono (i loro valori sono parole semplici: 1, true, q8_0)."""
    import shlex
    riga = next((r for r in testo.splitlines() if r.startswith("Environment=")), "")[len("Environment="):]
    try:
        coppie = shlex.split(riga)
    except ValueError:
        out = {}
        for nome in VARIABILI_KV:
            m = re.search(r"(?:^|[\s\"'])" + re.escape(nome) + r"=([^\s\"']*)", riga)
            if m and m[1]:
                out[nome] = m[1]
        return out
    return {k: v for k, _, v in (c.partition("=") for c in coppie) if k in VARIABILI_KV}


def _env_systemd(testo: str | None = None) -> dict:
    """Linux: le variabili del servizio `ollama` di systemd che il processo di Verice non vede:
    prima il servizio di sistema (`systemctl show ollama --property=Environment`), poi, se non
    espone nulla, quello dell'utente (`systemctl --user show ollama …`, installazioni senza root)."""
    if testo is not None:
        return _variabili_kv_da_environment(testo)
    for comando in (["systemctl", "show", "ollama", "--property=Environment"],
                    ["systemctl", "--user", "show", "ollama", "--property=Environment"]):
        trovate = _variabili_kv_da_environment(_esegui(comando, timeout=2.0))
        if trovate:
            return trovate
    return {}


def kv_rilevata(env=None, sistema: str | None = None) -> dict:
    """Tipo della cache KV di Ollama, dalle variabili d'ambiente.

    Ollama quantizza la cache solo con la flash attention: OLLAMA_KV_CACHE_TYPE vale se
    OLLAMA_FLASH_ATTENTION è attiva, altrimenti si assume f16 (la stima più alta, quindi
    prudente). Con `env` esplicito si leggono solo quelle variabili.

    Senza: se il demone di Ollama ha una configurazione sua (`launchctl getenv` su macOS per
    l'app nella barra dei menu, il servizio systemd di sistema o dell'utente su Linux), vale
    TUTTA quella, perché è lì che il server la legge; le variabili del terminale di Verice
    contano solo se il demone non ne ha nessuna (es. `ollama serve` lanciato a mano dalla stessa
    shell). Mai metà da una parte e metà dall'altra: una combinazione che nessun processo vede.
    Limite: un `ollama serve` lanciato a mano in un altro terminale può avere variabili diverse."""
    fonte = "variabili d'ambiente"
    if env is None:
        sistema = sistema or platform.system()
        esterne = _env_launchctl() if sistema == "Darwin" else _env_systemd() if sistema == "Linux" else {}
        if esterne:
            env = dict(esterne)
            fonte = "launchctl (app Ollama di macOS)" if sistema == "Darwin" else "servizio systemd di Ollama"
        else:
            env = {k: os.environ[k] for k in VARIABILI_KV if os.environ.get(k)}
    flash = _vero(env.get("OLLAMA_FLASH_ATTENTION"))
    chiesto = (env.get("OLLAMA_KV_CACHE_TYPE") or "").strip().lower()
    if flash and chiesto in FATTORI_KV:
        return {"tipo": chiesto, "flash_attention": True, "fonte": fonte,
                "spiegazione": f"OLLAMA_KV_CACHE_TYPE={chiesto} con OLLAMA_FLASH_ATTENTION attiva"}
    if chiesto and chiesto != "f16" and not flash:
        spiegazione = f"OLLAMA_KV_CACHE_TYPE={chiesto} ignorata: serve anche OLLAMA_FLASH_ATTENTION=1"
    elif chiesto and chiesto not in FATTORI_KV:
        spiegazione = f"OLLAMA_KV_CACHE_TYPE={chiesto} non riconosciuta: si assume f16"
    else:
        spiegazione = "default di Ollama"
    return {"tipo": "f16", "flash_attention": flash, "fonte": fonte, "spiegazione": spiegazione}


def comandi_kv(sistema: str | None) -> dict:
    """Come attivare flash attention e cache KV q8_0 sul sistema dell'utente: passi con testo
    e comando da copiare. Solo per la Modalità avanzata (è un pannello tecnico)."""
    if sistema == "Windows":
        passi = [{"testo": "Nel Prompt dei comandi o in PowerShell:",
                  "codice": "setx OLLAMA_FLASH_ATTENTION 1\nsetx OLLAMA_KV_CACHE_TYPE q8_0"},
                 {"testo": "Chiudi Ollama dall'icona vicino all'orologio e riaprilo: setx vale per i programmi "
                           "aperti dopo.", "codice": ""}]
    elif sistema == "Darwin":
        passi = [{"testo": "Nel Terminale:",
                  "codice": "launchctl setenv OLLAMA_FLASH_ATTENTION 1\nlaunchctl setenv OLLAMA_KV_CACHE_TYPE q8_0"},
                 {"testo": "Esci da Ollama dall'icona nella barra dei menu e riaprilo. launchctl setenv non resta "
                           "dopo il riavvio del Mac: ripeti i due comandi dopo ogni riavvio.", "codice": ""}]
    else:
        passi = [{"testo": "Apri la configurazione del servizio di Ollama:", "codice": "sudo systemctl edit ollama"},
                 {"testo": "Aggiungi queste righe, salva e chiudi l'editor:",
                  "codice": '[Service]\nEnvironment="OLLAMA_FLASH_ATTENTION=1"\nEnvironment="OLLAMA_KV_CACHE_TYPE=q8_0"'},
                 {"testo": "Riavvia il servizio:", "codice": "sudo systemctl restart ollama"},
                 {"testo": "Se invece avvii Ollama a mano:",
                  "codice": "OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q8_0 ollama serve"}]
    return {"sistema": sistema or "Linux", "passi": passi}


def kv_gib(info: dict, finestra: int = FINESTRA_STIMA, kv_type: str = "f16") -> float | None:
    """Cache KV in GiB (vedi `kv_stima`)."""
    return kv_stima(info, finestra, kv_type)[0]


def kv_stima(info: dict, finestra: int = FINESTRA_STIMA, kv_type: str = "f16") -> tuple[float | None, str]:
    """(cache KV in GiB, nota) dai metadati GGUF di /api/show (`model_info`), per `finestra`
    token e tipo `kv_type` (f16 = default di Ollama, q8_0, q4_0).

    Tiene conto degli strati a finestra scorrevole (Gemma: 5 su 6 vedono solo 1024 token) e
    del numero di teste KV per strato. Architetture ibride con attenzione lineare (qwen35,
    qwen3next: chiavi `ssm.*`): con `full_attention_interval` = N solo gli strati con
    (i + 1) multiplo di N hanno la cache per token, come in llama.cpp; gli altri hanno uno
    stato ricorrente fisso in f32 (stato SSM + stato della convoluzione), che non dipende né
    dalla finestra né da `kv_type`. Ibrida senza intervallo: tutti gli strati con la cache,
    stima per eccesso, e la nota «ibrida per eccesso» lo dichiara."""
    if kv_type not in FATTORI_KV:
        raise ValueError(f"tipo di cache KV sconosciuto: {kv_type}")
    try:
        return _kv_stima(info or {}, finestra, kv_type)
    except (TypeError, ValueError, ZeroDivisionError, IndexError, AttributeError):
        # Metadati GGUF di forma inattesa (un campo None, una lista vuota, un testo): stima
        # assente, come per i metadati mancanti, invece di far cadere /api/vestiti e /api/hardware.
        return None, ""


def _intero(v) -> int | None:
    """Un intero positivo dai metadati, o None (None, liste, testi, bool, zero o negativi)."""
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


def _kv_stima(info: dict, finestra: int, kv_type: str) -> tuple[float | None, str]:
    arch = info.get("general.architecture")
    if not arch or not isinstance(arch, str):
        return None, ""
    g = lambda k, d=None: info.get(f"{arch}.{k}", d)
    strati = _intero(g("block_count"))
    teste = g("attention.head_count_kv")
    if teste is None:
        teste = g("attention.head_count")
    if isinstance(teste, list):
        # Per strato: valori non interi (None) o liste vuote non danno una stima.
        if not teste or any(_intero(h) is None and h != 0 for h in teste):
            return None, ""
    else:
        teste = _intero(teste)
    if not strati or strati > MAX_STRATI_KV or not teste:
        return None, ""
    teste_q = g("attention.head_count")
    teste_q = max(teste_q) if isinstance(teste_q, list) and teste_q and all(_intero(h) for h in teste_q) else _intero(teste_q)
    ibrida = g("ssm.state_size") is not None or g("full_attention_interval") is not None
    intervallo = g("full_attention_interval")
    intervallo = intervallo if isinstance(intervallo, int) and intervallo > 0 else None
    stato_ssm = 0
    if ibrida and intervallo:
        d_state, interno = g("ssm.state_size", 0) or 0, g("ssm.inner_size", 0) or 0
        kernel, gruppi = g("ssm.conv_kernel", 0) or 0, g("ssm.group_count", 0) or 0
        stato_ssm = (d_state * interno + max(0, kernel - 1) * (interno + 2 * gruppi * d_state)) * 4
    dim_k = _intero(g("attention.key_length")) or ((_intero(g("embedding_length")) or 0) // (teste_q or 1))
    dim_v = _intero(g("attention.value_length")) or dim_k
    if not dim_k:
        return None, ""
    finestra_swa = _intero(g("attention.sliding_window"))
    schema = g("attention.sliding_window_pattern")
    schema = schema if isinstance(schema, list) and schema else None     # [] = nessuno strato a finestra
    totale, fisso = 0, 0
    for i in range(strati):
        if ibrida and intervallo and (i + 1) % intervallo:
            fisso += stato_ssm          # strato ricorrente: niente cache per token
            continue
        h = teste[i % len(teste)] if isinstance(teste, list) else teste
        swa = bool(finestra_swa) and schema is not None and bool(schema[i % len(schema)])
        if swa:
            k = _intero(g("attention.key_length_swa")) or dim_k
            v = _intero(g("attention.value_length_swa")) or dim_v
            totale += min(finestra, finestra_swa) * h * (k + v) * 2
        else:
            totale += finestra * h * (dim_k + dim_v) * 2
    nota = ("ibrida" if intervallo else "ibrida per eccesso") if ibrida else ""
    return (totale * FATTORI_KV[kv_type] + fisso) / GIB, nota


def _pavimento_memoria(dimensione_byte: int, info: dict | None, finestra: int, kv_type: str) -> float:
    """Il minimo fisico: i pesi del file, la cache KV della finestra chiesta e i buffer. Senza i
    metadati della cache vale la stima grossolana, che è più alta: non si può dire di meno."""
    kv = kv_gib(info or {}, finestra, kv_type)
    peso = dimensione_byte / GIB
    return peso * 1.1 + 1.0 if kv is None else peso + kv + SOVRACCARICO_GIB


def memoria_modello(nome: str, dimensione_byte: int | None, info: dict | None = None,
                    finestra: int = FINESTRA_STIMA, kv_type: str = "f16") -> tuple[float | None, str]:
    """(GiB a num_ctx `finestra` con cache KV `kv_type`, provenienza).

    - «misurata»: solo per i modelli in tabella e solo nella configurazione misurata
      (32768, f16);
    - in tabella ma con un'altra finestra o un'altra cache: la misura meno la cache KV a
      32768 f16 più quella chiesta («stimata dalla misura»); senza metadati, la misura
      stessa, che è un tetto (la cache non può che essere più piccola);
    - altrimenti file + cache KV + buffer («stimata»; sul 12b 7,8 GiB contro 7,6 misurati),
      o 1,1 × file + 1 GiB senza metadati («stimata grossolanamente»).
    Mai sotto _pavimento_memoria: una misura vecchia più bassa del peso attuale del file dava il
    12b (8,02 GB) più leggero dell'e4b (6,58 GB). Dove vince il pavimento la provenienza è
    «stimata dal peso del file»: non è più una misura.
    Con una cache quantizzata la provenienza lo dice: «stimata (KV q8_0)»."""
    tipo = "" if kv_type == "f16" else f" (KV {kv_type})"
    for prefisso, gib in MEMORIA_MISURATA_GIB.items():
        if nome == prefisso or nome.startswith(prefisso + "-") or nome == prefisso + ":latest":
            kv_misura, kv_qui = kv_gib(info or {}), kv_gib(info or {}, finestra, kv_type)
            if finestra == FINESTRA_STIMA and kv_type == "f16":
                stima, provenienza = gib, "misurata"
            elif kv_misura is None or kv_qui is None:
                stima, provenienza = gib, "misurata a 32k, per eccesso" + tipo
            else:
                stima, provenienza = gib - kv_misura + kv_qui, "stimata dalla misura" + tipo
            minimo = _pavimento_memoria(dimensione_byte, info, finestra, kv_type) if dimensione_byte else 0.0
            return (stima, provenienza) if stima >= minimo else (minimo, "stimata dal peso del file" + tipo)
    if not dimensione_byte:
        return None, "sconosciuta"
    kv, nota = kv_stima(info or {}, finestra, kv_type)
    if kv is None:
        return dimensione_byte / GIB * 1.1 + 1.0, "stimata grossolanamente"
    if nota == "ibrida per eccesso":
        return dimensione_byte / GIB + kv + SOVRACCARICO_GIB, "stimata per eccesso (architettura ibrida)" + tipo
    return dimensione_byte / GIB + kv + SOVRACCARICO_GIB, "stimata" + tipo


def _parametri_esperti(info: dict, parametri: float) -> float | None:
    """Quanti parametri stanno negli esperti, dalle dimensioni dichiarate nei metadati GGUF. Esatto sui
    sei MoE confrontati con i tensori veri il 18/12 (Gemma 4 26B e 26B QAT, gpt-oss, Nemotron 3.5,
    Inkling 2, Qwen 4); None se i metadati non bastano."""
    arch = info.get("general.architecture")
    g = lambda k: info.get(f"{arch}.{k}")
    esperti, larghezza, strati = (_intero(g(k)) for k in ("expert_count", "embedding_length", "block_count"))
    interno = g("feed_forward_length")
    per_strato = interno if isinstance(interno, list) else None
    interno = _intero(g("expert_feed_forward_length")) or _intero(interno)
    if not (esperti and larghezza and strati and interno) or strati > MAX_STRATI_KV:
        return None
    if per_strato:                  # zero = strato senza rete feed-forward (Nemotron alterna Mamba ed esperti)
        strati = sum(1 for x in per_strato if _intero(x))
    strati -= _intero(g("leading_dense_block_count")) or 0
    # Tre matrici per esperto (gate, up, down); due nelle reti senza gate, riconosciute perché con tre
    # gli esperti supererebbero i parametri dell'intero modello.
    for matrici in (3, 2):
        totale = strati * esperti * matrici * larghezza * interno
        if 0 < totale < parametri:
            return float(totale)
    return None


def ripartizione_moe(dimensione_byte: int | None, info: dict | None, parametri_b: float | None = None,
                     parametri_attivi_b: float | None = None) -> dict | None:
    """Come si dividono i pesi di un MoE: {"fissi_gib" (da tenere in VRAM), "esperti_gib", "ingresso_gib"
    (tabelle che restano comunque in RAM), "quota_attiva" (esperti usati a ogni token, None se non
    dichiarata), "provenienza"}. None per un modello denso o se non si può dire.

    È un MoE solo se i metadati dichiarano degli esperti: gemma4:e4b ha 4 miliardi di parametri attivi
    su 8, ma sono embedding per strato, e di esperti non ne ha.

    Nell'ordine: i tensori veri (motori.info_modello li legge dal file), le dimensioni nei metadati,
    i parametri totali e attivi. Negli ultimi due casi i fissi si contano ad almeno 8 bit per parametro
    (q8_0: 34 byte ogni 32 valori): di solito sono quantizzati meno degli esperti, e la sola
    proporzione li sottostima."""
    info = info or {}
    arch = info.get("general.architecture")
    if not dimensione_byte or not isinstance(arch, str):
        return None
    esperti, usati = _intero(info.get(f"{arch}.expert_count")), _intero(info.get(f"{arch}.expert_used_count"))
    if not esperti:
        return None
    quota = usati / esperti if usati and usati <= esperti else None
    esito = lambda fissi, exps, ingresso, da: {"fissi_gib": fissi / GIB, "esperti_gib": exps / GIB,
                                               "ingresso_gib": ingresso / GIB, "quota_attiva": quota, "provenienza": da}
    veri = _intero(info.get("verice.esperti_byte"))
    if veri and veri < dimensione_byte:
        ingresso = min(_intero(info.get("verice.ingresso_byte")) or 0, dimensione_byte - veri)
        # I fissi per differenza: la dimensione del modello comprende anche il modulo per le immagini.
        return esito(dimensione_byte - veri - ingresso, veri, ingresso, "letta dal file")
    conteggio = info.get("general.parameter_count")
    parametri = float(conteggio) if _numero(conteggio, 1, 1e16) else (parametri_b or 0) * 1e9
    if not parametri:
        return None
    negli_esperti, da = _parametri_esperti(info, parametri), "stimata dai metadati"
    if negli_esperti is None and parametri_attivi_b and quota and quota < 1:
        # attivi = fissi + quota × esperti, totali = fissi + esperti.
        negli_esperti, da = (parametri - parametri_attivi_b * 1e9) / (1 - quota), "stimata dai parametri"
    if not negli_esperti or not 0 < negli_esperti < parametri:
        return None
    fissi = max(dimensione_byte * (1 - negli_esperti / parametri), (parametri - negli_esperti) * 34 / 32)
    return esito(fissi, dimensione_byte - fissi, 0, da) if fissi < dimensione_byte else None


def _adattamento_moe(memoria_gib: float, hw: dict, moe: dict) -> dict | None:
    """«moe_offload» se il MoE gira con gli esperti in RAM e tutto il resto sulla scheda video, o None.
    Il motore riempie la VRAM rimasta con gli esperti che ci stanno: i limiti sulla RAM si applicano a
    quelli che restano fuori, non a tutti."""
    vram, ram = vram_utile(hw), ram_utile(hw)
    if vram is None or ram is None:
        return None
    # La cache KV sta con i fissi: è ciò che memoria_modello ha aggiunto al peso del file.
    contorno = max(0.0, memoria_gib - moe["fissi_gib"] - moe["esperti_gib"] - moe["ingresso_gib"])
    fissi = moe["fissi_gib"] + contorno + SOVRACCARICO_MOE_GIB - SOVRACCARICO_GIB
    in_ram = max(0.0, moe["esperti_gib"] - (vram - fissi))
    if fissi > vram or in_ram > ram * QUOTA_RAM_ESPERTI or in_ram + moe["ingresso_gib"] > ram:
        return None
    esito = {"dove": "moe_offload", "esperti_in_ram_gib": round(in_ram, 1), "ripartizione": moe["provenienza"],
             "spiegazione": f"~{in_ram:.1f} GiB di esperti nella RAM, il resto sulla scheda video "
                            f"(ripartizione {moe['provenienza']})"}
    if moe["quota_attiva"]:
        # Niente token/s: la frequenza della RAM si legge, quanti canali lavorano no.
        per_token = in_ram * GIB / 1e9 * moe["quota_attiva"]
        esito["velocita_stimata"] = "scorrevole" if per_token <= GB_ATTIVI_CPU_VELOCE else "lenta"
        esito["spiegazione"] += f"; velocità {esito['velocita_stimata']} (stimata: {per_token:.1f} GB letti dalla RAM a ogni token)"
    return esito


def adattamento(memoria_gib: float | None, hw: dict, moe: dict | None = None) -> dict:
    """Dove gira il modello su questo computer: «gpu», «moe_offload» (gli esperti di un MoE in RAM, il
    resto sulla GPU), «mista» (parte sulla CPU, più lento), «cpu» o «non_entra». Le soglie sono stime
    prudenti, non misure.

    `moe`: la ripartizione_moe del modello, da passare solo se il motore sa tenere in RAM i soli esperti
    (motori.esperti_in_ram). Senza, il risultato è quello per strati interi. Vale solo con una GPU
    dedicata: nella memoria unificata gli esperti in RAM occuperebbero la stessa memoria."""
    if memoria_gib is None:
        return {"dove": "sconosciuto", "spiegazione": "dimensione del modello sconosciuta"}
    ram_libera = ram_utile(hw) or 0.0
    if hw.get("memoria_unificata"):
        budget = memoria_gpu(hw)
        if memoria_gib <= budget:
            spiegazione = f"entra nella memoria concessa alla GPU ({budget:.1f} GiB)"
            comodo = budget_unificata_interattivo(hw)
            if comodo and memoria_gib > comodo:
                spiegazione += (f" (oltre il margine comodo interattivo di {comodo:.1f} GiB: può mettere "
                                "sotto pressione macOS se hai altre app aperte)")
            return {"dove": "gpu", "spiegazione": spiegazione}
        # Oltre il tetto Ollama mette sulla GPU gli strati che entrano e il resto sulla CPU,
        # nella stessa memoria: gira, più lento, finché il totale sta nella RAM.
        if memoria_gib <= ram_libera:
            return {"dove": "mista", "spiegazione": f"circa il {budget / memoria_gib:.0%} sulla GPU ({budget:.1f} GiB "
                                                    "concessi da macOS), il resto sulla CPU: più lento"}
        return {"dove": "non_entra", "spiegazione": f"servono ~{memoria_gib:.1f} GiB, disponibili ~{ram_libera:.1f}"}
    vram = vram_utile(hw)
    if vram is not None and memoria_gib <= vram:
        return {"dove": "gpu", "spiegazione": f"entra tutto nella VRAM ({vram:.1f} GiB utili)"}
    if moe and (con_esperti := _adattamento_moe(memoria_gib, hw, moe)):
        return con_esperti
    if vram is not None and memoria_gib <= vram + ram_libera:
        quota = vram / memoria_gib
        return {"dove": "mista", "spiegazione": f"circa il {quota:.0%} sulla GPU, il resto sulla CPU: più lento"}
    if memoria_gib <= ram_libera:
        return {"dove": "cpu", "spiegazione": f"gira sulla CPU ({ram_libera:.1f} GiB di RAM utili): lento"}
    return {"dove": "non_entra", "spiegazione": f"servono ~{memoria_gib:.1f} GiB, disponibili ~{(vram or 0.0) + ram_libera:.1f}"}


def dove_gira(m: dict, hw: dict, finestra: int, kv_type: str = "f16") -> str:
    """Dove gira per la stima un modello di consiglia() a una finestra precisa."""
    return _valuta_con_esatta([m], hw, finestra, kv_type)[0][0]["dove"]


_ORDINE_DOVE = {"gpu": 0, "moe_offload": 1, "mista": 2, "cpu": 3, "sconosciuto": 4, "non_entra": 5}
DOVE_GIRA = ("gpu", "moe_offload", "mista", "cpu")      # i valori di «dove» con cui il modello parte


def _valuta_con_esatta(modelli: list[dict], hw: dict, finestra: int, kv_type: str) -> tuple[list[dict], dict[str, float | None]]:
    valutati, esatte = [], {}
    for m in modelli:
        mem, provenienza = memoria_modello(m["nome"], m.get("dimensione"), m.get("info"), finestra, kv_type)
        esatte[m["nome"]] = mem
        moe = ripartizione_moe(m.get("dimensione"), m.get("info")) if m.get("esperti_in_ram") else None
        valutati.append({"nome": m["nome"], "memoria_gib": None if mem is None else round(mem, 1),
                         "memoria_provenienza": provenienza, **adattamento(mem, hw, moe)})
    return valutati, esatte


def _valuta(modelli: list[dict], hw: dict, finestra: int, kv_type: str) -> list[dict]:
    return _valuta_con_esatta(modelli, hw, finestra, kv_type)[0]


# ---------- modelli fuori catalogo: punteggio euristico («il caso del modello nuovo», 11/12) ----------
# Esce qwen4:14b e l'utente lo installa: non è nel catalogo, e con le sole PREFERENZE (prefissi)
# finiva in fondo, dietro al qwen3.5:9b che sostituisce. Qui si legge il tag (famiglia, versione,
# taglia, specializzazione) e i metadati di /api/show, e il modello nuovo si mette nell'ordine del
# compito accanto ai parenti del catalogo. È un giudizio, non una misura: la spiegazione lo dice.
_NON_GENERATIVI = re.compile(
    r"embed|(?<![a-z])bge(?![a-z])|rerank|whisper|minilm|(?:^|/)(?:bak)?llava(?![a-z])|(?:^|[/-])(?:gte|e5)-", re.I
)
_PREFISSO_VENDOR = re.compile(r"^(?:meta|google|microsoft|mistralai|alibaba|nvidia)-(?=[a-z])")
_ARCHITETTURE_NON_GENERATIVE = ("bert", "clip", "whisper", "t5encoder")
_SPECIALISTI_CODICE = re.compile(r"coder|code|devstral|codestral|starcoder", re.I)
_DOVE_BREVE = {"gpu": "100% GPU", "moe_offload": "GPU, esperti in RAM", "mista": "GPU + CPU", "cpu": "solo CPU",
               "sconosciuto": "memoria non dichiarata", "non_entra": "potrebbe non entrare in memoria"}
CONTESTO_MINIMO_RAPPORTO = 32768
# «Stessa classe di memoria»: un modello nuovo scavalca il parente del catalogo solo se non è
# molto più piccolo (qwen4:0.6b non deve passare davanti a qwen3.5:9b). Dove gira lo decidono poi
# i passi di consiglia (prima tutto in VRAM, poi misto, poi CPU), come per il catalogo.
RAPPORTO_TAGLIA_MINIMO = 0.5


def _versione(testo: str) -> tuple[int, ...]:
    """Il primo numero che non è una taglia («14b», «8x7b», «135m») né una data YYMM/YYYY: «qwen3.5» → (3, 5)."""
    for m in re.finditer(r"\d+(?:\.\d+)*", testo):
        dopo = testo[m.end():m.end() + 1]
        if dopo in ("b", "x", "m") or testo[max(0, m.start() - 1):m.start()] in ("e", "a"):
            continue
        parti = tuple(int(x) for x in m.group(0).split(".") if x)
        if len(parti) == 1 and len(m.group(0)) == 4 and parti[0] >= 2000:
            continue
        return parti
    return ()


def _taglia(nome: str, info: dict) -> float | None:
    """Miliardi di parametri: dai metadati (general.parameter_count) o dal nome («14b», «e4b»,
    «8x7b», «26b-a4b» = 26 totali, «135m»). None se non si sa."""
    pc = info.get("general.parameter_count")
    if isinstance(pc, (int, float)) and not isinstance(pc, bool) and pc > 0:
        return pc / 1e9
    m = re.search(r"(\d+)x(\d+(?:\.\d+)?)b(?![a-z0-9])", nome)
    if m:
        return int(m.group(1)) * float(m.group(2))
    m = re.search(r"(?:^|[^a-z0-9.])e?(\d+(?:\.\d+)?)([bm])(?![a-z0-9])", nome)
    if m:
        return float(m.group(1)) / (1 if m.group(2) == "b" else 1000)
    return None


def analizza_tag(nome: str, info: dict | None = None) -> dict:
    """Che cosa si capisce di un modello dal nome e da /api/show, senza averlo provato.

    famiglia/versione dal nome del repo («qwen4-coder» → qwen, (4,); per «hf.co/utente/Repo» conta
    l'ultimo pezzo), taglia in miliardi, «codice» se il nome dice coder/code/devstral/codestral/
    starcoder, «non_generativo» per embedding, reranker, whisper e llava puro (non si instradano
    mai), contesto massimo e supporto agli strumenti (None = non dichiarato)."""
    info = info or {}
    basso = nome.lower()
    repo = basso.split(":", 1)[0] if not basso.startswith("hf.co/") else basso.rsplit(":", 1)[0]
    ultimo = repo.rsplit("/", 1)[-1]
    base_fam = _PREFISSO_VENDOR.sub("", ultimo)
    m = re.match(r"[a-z]+", base_fam)
    famiglia = m.group(0) if m else base_fam
    architettura = str(info.get("general.architecture") or "").lower()
    contesto = next((v for k, v in info.items() if k.endswith(".context_length")
                     and isinstance(v, int) and not isinstance(v, bool)), None)
    capacita = info.get("verice.capabilities")
    strumenti = None if not isinstance(capacita, list) else "tools" in capacita
    return {"nome": nome, "famiglia": famiglia, "versione": _versione(base_fam[len(famiglia):]),
            "taglia": _taglia(basso, info), "codice": bool(_SPECIALISTI_CODICE.search(ultimo)),
            "non_generativo": bool(_NON_GENERATIVI.search(repo)) or any(a in architettura for a in _ARCHITETTURE_NON_GENERATIVE)
                              or (isinstance(capacita, list) and "embedding" in capacita and "completion" not in capacita),
            "contesto": contesto, "strumenti": strumenti}


def escluso_dal_routing(nome: str, info: dict | None = None) -> bool:
    """Embedding, reranker, trascrizione e llava puro: installati per altro, mai per rispondere."""
    return analizza_tag(nome, info)["non_generativo"]


def _prefissi_catalogo(cat: dict) -> tuple[str, ...]:
    pref = {m["prefisso"] for m in cat["modelli"]}
    for chiave in ("preferenze", "preferenze_cpu"):
        for elenco in cat[chiave].values():
            pref.update(elenco)
    return tuple(sorted(pref))


def _prefissi_compito(cat: dict, compito: str) -> tuple[str, ...]:
    """I prefissi del catalogo che l'ordine di questo compito nomina davvero (GPU e CPU)."""
    return tuple(cat["preferenze"][compito]) + tuple(cat["preferenze_cpu"].get(compito, ()))


def _stessa_classe(nuovo: dict, vecchio: dict) -> bool:
    return nuovo["taglia"] is None or vecchio["taglia"] is None or \
        nuovo["taglia"] >= RAPPORTO_TAGLIA_MINIMO * vecchio["taglia"]


def _posizione(u: dict, compito: str, base: list[dict], famiglie: dict[str, tuple]) -> tuple[int, str]:
    """(indice nell'ordine del catalogo davanti a cui va `u`, motivo). len(base) = in fondo."""
    fondo = len(base)
    if compito == "rapporto" and u["contesto"] is not None and u["contesto"] < CONTESTO_MINIMO_RAPPORTO:
        return fondo, "contesto_corto"
    if compito == "sicurezza_analisi" and u["strumenti"] is False:
        return fondo, "senza_strumenti"
    # Uno specialista del codice non scavalca i generalisti negli altri compiti (come nel catalogo,
    # dove devstral compare solo nel codice): resta in fondo, ultimo ripiego.
    if compito != "codice" and u["codice"]:
        return fondo, "specialista_codice_altrove"
    # Una generazione più vecchia di quella del catalogo (qwen2.5-coder accanto a qwen3.5) non scavalca.
    vecchia = bool(u["versione"]) and u["famiglia"] in famiglie and u["versione"] < famiglie[u["famiglia"]]
    if compito == "codice" and u["codice"] and not vecchia:
        primo = next((i for i, c in enumerate(base) if not c["codice"]), fondo)
        if primo == fondo or _stessa_classe(u, base[primo]):
            return primo, "specialista_codice"
    for i, c in enumerate(base):
        if c["famiglia"] != u["famiglia"] or not u["versione"] or not c["versione"]:
            continue
        if u["versione"] > c["versione"] and _stessa_classe(u, c):
            return i, "versione_nuova"
        if u["versione"] == c["versione"] and u["taglia"] and c["taglia"] and u["taglia"] > c["taglia"]:
            return i, "taglia_maggiore"
        if u["versione"] == c["versione"] and u["taglia"] and c["taglia"] and u["taglia"] == c["taglia"]:
            return i + 1, "variante_catalogo"
    return fondo, "fuori_catalogo"


def _chiave_ignoto(u: dict, compito: str) -> tuple:
    """Fra i modelli fuori catalogo nello stesso posto: prima la specializzazione del compito,
    poi il più capace (taglia), poi la versione più recente."""
    bonus = {"codice": u["codice"], "sicurezza_analisi": u["strumenti"] is True,
             "rapporto": (u["contesto"] or 0) >= CONTESTO_MINIMO_RAPPORTO}.get(compito, False)
    gruppo = 0 if bonus else 2 if (u["codice"] and compito != "codice") else 1
    return (gruppo, -(u["taglia"] or 0.0), tuple(-x for x in u["versione"]), u["nome"])


def ordine_compito(compito: str, ignoti: list[dict], cat: dict | None = None) -> list[tuple[str, str, str]]:
    """L'ordine di preferenza del compito: [(tipo, valore, motivo)], tipo «prefisso» (una voce
    del catalogo, confrontata con startswith come sempre) o «nome» (un modello installato fuori
    catalogo, confrontato per intero). `ignoti` = analizza_tag dei modelli fuori catalogo."""
    cat = _cat(cat)
    preferiti = cat["preferenze"][compito]
    base = [analizza_tag(p) for p in preferiti]
    famiglie: dict[str, tuple] = {}
    for m in cat["modelli"]:
        a = analizza_tag(m["prefisso"])
        if a["versione"]:
            famiglie[a["famiglia"]] = max(famiglie.get(a["famiglia"], ()), a["versione"])
    posti: dict[int, list] = {}
    for u in ignoti:
        i, motivo = _posizione(u, compito, base, famiglie)
        posti.setdefault(i, []).append((u, motivo))
    motivo_catalogo = "catalogo_utente" if compito in cat["personalizzati"] else "catalogo"
    ordine = []
    for i in range(len(preferiti) + 1):
        for u, motivo in sorted(posti.get(i, []), key=lambda x: _chiave_ignoto(x[0], compito)):
            ordine.append(("nome", u["nome"], motivo))
        if i < len(preferiti):
            ordine.append(("prefisso", preferiti[i], motivo_catalogo))
    return ordine


def _prefisso_corrisponde(nome: str, prefisso: str) -> bool:
    if not nome.startswith(prefisso):
        return False
    if len(nome) == len(prefisso):
        return True
    if prefisso[-1].isdigit():
        return nome[len(prefisso)] in (":", "-", "_")
    return True


def _corrisponde(nome: str, voce: tuple[str, str, str]) -> bool:
    return _prefisso_corrisponde(nome, voce[1]) if voce[0] == "prefisso" else nome == voce[1]


def _spiegazione(scelta: dict | None, voce: tuple | None, ignoti: dict[str, dict]) -> str:
    """Una riga per la Modalità avanzata: perché proprio questo modello."""
    if not scelta or not voce:
        return "Nessun modello installato adatto a questo compito su questo computer."
    a = ignoti.get(scelta["nome"]) or analizza_tag(scelta["nome"])
    famiglia = a["famiglia"].capitalize()
    motivi = {"catalogo": "primo del catalogo per questo compito fra quelli installati",
              "catalogo_utente": "primo nell'ordine di catalogo_utente.json",
              "versione_nuova": f"versione più recente della famiglia {famiglia}, non in catalogo",
              "taglia_maggiore": f"variante più grande della famiglia {famiglia}, non in catalogo",
              "variante_catalogo": f"variante fuori catalogo della famiglia {famiglia} (stessa generazione e taglia)",
              "specialista_codice": "specializzato per il codice, non in catalogo",
              "contesto_corto": f"non in catalogo, contesto dichiarato {(a['contesto'] or 0) // 1024}k sotto i 32k",
              "senza_strumenti": "non in catalogo e senza supporto agli strumenti",
              "specialista_codice_altrove": "specializzato per il codice, unico ripiego per questo compito",
              "ripiego_catalogo": "in catalogo ma non fra i preferiti di questo compito: unico ripiego installato",
              "calibrato": "il migliore sulle micro-prove fatte su questo computer, a pari memoria",
              "fuori_catalogo": "non in catalogo: il più capace fra gli altri installati"}
    testo = motivi.get(voce[2], voce[2])
    if voce[0] == "nome":
        extra = []
        if a["taglia"]:
            extra.append(f"{a['taglia']:.3g}B parametri")
        if a["strumenti"]:
            extra.append("supporta gli strumenti")
        if a["contesto"] and a["contesto"] >= CONTESTO_MINIMO_RAPPORTO:
            extra.append(f"contesto fino a {a['contesto'] // 1024}k")
        testo += "".join(f", {x}" for x in extra)
    return f"Scelto `{scelta['nome']}` ({testo}; {_DOVE_BREVE.get(scelta['dove'], scelta['dove'])})"


def consiglia(hw: dict, modelli: list[dict], kv_type: str = "f16", cat: dict | None = None,
              calibrazione: dict | None = None) -> dict:
    """modelli: [{"nome", "dimensione", "info", "esperti_in_ram"?, "prova"?}] dai server locali (info =
    model_info di Ollama; esperti_in_ram = motori.esperti_in_ram, assente vale falso; prova =
    calibrazione.prova_avvio_di, già filtrata: un modello che lì è andato male per un compito si
    sceglie solo se non c'è altro, vedi _bocciato).

    Ogni compito si valuta alla sua finestra tipica (CONTESTO_COMPITO) e con la cache KV
    `kv_type`. Chat e codice: il primo modello delle PREFERENZE che entra tutto in VRAM
    (o un MoE di MOE_POCHI_ATTIVI anche misto); se nessuno, il primo MoE con gli esperti in
    RAM; se nessuno, il primo che gira «misto»; se nessuno, il migliore sulla CPU. Rapporto:
    il primo che gira almeno «misto», poi la CPU. L'elenco `modelli` è valutato a 32768,
    la finestra più grande che Verice usa.
    I modelli installati fuori catalogo entrano nell'ordine di ogni compito con ordine_compito;
    embedding e simili (escluso_dal_routing) non entrano mai. `cat`: il catalogo effettivo
    (catalogo_effettivo), altrimenti quello incluso.

    Anche un modello DEL catalogo che le preferenze di un compito non nominano (gpt-oss, che non
    compare in nessun elenco; devstral fuori dal codice) entra nell'ordine di quel compito con la
    stessa euristica, come ultimo ripiego: senza, installato da solo dava «modello: None» (12/12).

    `calibrazione` (facoltativo, retrocompatibile): le voci di calibrazione.leggi()["modelli"].
    Riordina solo dentro lo stesso livello di memoria e solo fra modelli davvero provati su questa
    macchina; senza, o per i modelli non calibrati, il consiglio è identico a prima (vedi
    _scelta_calibrata)."""
    cat = _cat(cat)
    tua = fascia(hw)
    valutati, esatte_32k = _valuta_con_esatta(modelli, hw, FINESTRA_STIMA, kv_type)
    analisi = {m["nome"]: analizza_tag(m["nome"], m.get("info")) for m in modelli}
    for v in valutati:
        v["escluso_dal_routing"] = analisi[v["nome"]]["non_generativo"]
    prefissi = _prefissi_catalogo(cat)
    generativi = {n: a for n, a in analisi.items() if not a["non_generativo"]}
    ignoti = {n: a for n, a in generativi.items()
              if not any(_prefisso_corrisponde(n, p) for p in prefissi)}
    budget_comodo = budget_unificata_interattivo(hw) if hw.get("memoria_unificata") else None
    calibrati = _calibrati(modelli, calibrazione)
    # Capacità dei modelli per il tie-breaker della calibrazione (vedi _scelta_calibrata).
    taglie = {m["nome"]: taglia_utile(m, analisi.get(m["nome"])) for m in modelli}
    compiti = []
    for compito in COMPITI_CATALOGO:
        finestra = CONTESTO_COMPITO[compito]
        qui, esatte_qui = (valutati, esatte_32k) if finestra == FINESTRA_STIMA else _valuta_con_esatta(
            modelli, hw, finestra, kv_type)
        qui = [v for v in qui if not analisi[v["nome"]]["non_generativo"]]
        ordine = ordine_compito(compito, list(ignoti.values()), cat)
        # In catalogo ma non fra i preferiti di QUESTO compito (gpt-oss, che nessun elenco nomina;
        # devstral fuori dal codice): ultimo ripiego, dopo ogni preferenza e ogni ignoto, così non
        # scavalca mai un generalista né un ordine scelto in catalogo_utente.json.
        prefissi_qui = _prefissi_compito(cat, compito)
        ripieghi = {n: a for n, a in generativi.items() if n not in ignoti
                    and not any(_prefisso_corrisponde(n, p) for p in prefissi_qui)}
        ordine += [("nome", u["nome"],
                    "specialista_codice_altrove" if u["codice"] and compito != "codice" else "ripiego_catalogo")
                   for u in sorted(ripieghi.values(), key=lambda u: _chiave_ignoto(u, compito))]
        passi = [("mista", ordine), ("cpu", [("prefisso", p, "catalogo") for p in cat["preferenze_cpu"][compito]] + ordine)]
        if compito in COMPITI_SOLO_VRAM_PRIMA:
            passi[:0] = [("gpu", ordine), ("moe_offload", ordine)]
            if hw.get("memoria_unificata"):
                passi.insert(0, ("comodo", ordine))
        # Prima tutti i passi senza i bocciati dalla prova di avvio, poi da capo con loro: un modello che va
        # male è meglio di nessun modello. Un ordine scelto a mano in catalogo_utente.json non si tocca.
        bocciati = {} if compito in cat["personalizzati"] else {
            m["nome"]: motivo for m in modelli if (motivo := _bocciato(m.get("prova"), compito))}
        passi = [(s, e, bocciati) for s, e in passi] + ([(s, e, {}) for s, e in passi] if bocciati else [])
        scelta = voce_scelta = None
        for soglia, elenco, esclusi in passi:
            # Tutti i candidati ammessi a questo passo, non solo il primo: la calibrazione locale
            # riordina DENTRO il passo (stesso livello di memoria), e per farlo deve vederli tutti.
            candidati = []
            for i, voce in enumerate(elenco):
                adatti = [v for v in qui if v["nome"] not in esclusi and _corrisponde(v["nome"], voce)
                          and _ammesso(v, soglia, cat["moe"], mem_esatta=esatte_qui.get(v["nome"]),
                                       budget_comodo=budget_comodo)]
                # Fra le varianti dello stesso modello: prima chi gira meglio, poi il nome più corto.
                # Il tag base batte i derivati come «…-t2» (Modelfile con num_gpu limitato per
                # emulare una fascia, 5/12): con l'ordine di Ollama la scelta cadeva su quello.
                if adatti:
                    migliore = min(adatti, key=lambda v: (_ORDINE_DOVE[v["dove"]], len(v["nome"])))
                    candidati.append((i, voce, migliore))
                    if not scelta:
                        scelta, voce_scelta = migliore, voce
            if scelta:
                if calibrati:
                    scelta, voce_scelta = _scelta_calibrata(candidati, scelta, voce_scelta, compito,
                                                            calibrati, ignoti, cat["personalizzati"],
                                                            taglie)
                break
        prove = [e for e in EVIDENZE if e["compito"] == compito and scelta and e.get("prova") != "banco"
                 and scelta["nome"].startswith(e["modello"].split("-it-")[0])]
        banco = _banco_di(scelta, compito, modelli) if scelta else None
        # Un ripiego è scelto per «nome» come gli ignoti, ma in catalogo c'è: non va dichiarato fuori.
        fuori = bool(voce_scelta and voce_scelta[0] == "nome" and voce_scelta[1] in ignoti)
        tarato = calibrati.get(scelta["nome"]) if scelta else None
        dettaglio_cal = None
        if tarato is not None:
            dettaglio_cal = {"punteggio": round(tarato[0][compito], 1) if tarato[0].get(compito) is not None else None,
                             "tok_s": tarato[1], "json": tarato[2].get("json"), "codice": tarato[2].get("codice"),
                             "fedelta": tarato[2].get("fedelta"),
                             "testo": _testo_calibrazione(compito, tarato[2], tarato[1], tarato[3]),
                             "lungo": _voto_lungo(tarato[3], compito),
                             "decisiva": bool(voce_scelta and voce_scelta[2] == "calibrato")}
        spiegazione = _spiegazione(scelta, voce_scelta, {**ripieghi, **ignoti})
        if dettaglio_cal:
            spiegazione += f" — {dettaglio_cal['testo']}"
        compiti.append({"compito": compito, "nome": NOMI_COMPITI[compito],
                        "modello": scelta["nome"] if scelta else None,
                        "dove": scelta["dove"] if scelta else None,
                        "finestra": finestra,
                        "memoria_gib": scelta["memoria_gib"] if scelta else None,
                        "evidenze": prove,
                        "misurato": bool(prove),
                        "banco": banco,
                        "fuori_catalogo": fuori,
                        "calibrato": dettaglio_cal is not None,
                        "calibrazione": dettaglio_cal,
                        "spiegazione": spiegazione,
                        "nota": _nota(scelta, prove, tua["codice"], fuori, banco)
                        + (f" Attenzione: {bocciati[scelta['nome']]}." if scelta and scelta["nome"] in bocciati else "")})
    valutati.sort(key=lambda v: (_ORDINE_DOVE[v["dove"]], -(v["memoria_gib"] or 0)))
    return {"fascia": tua, "compiti": compiti, "modelli": valutati, "finestra_modelli": FINESTRA_STIMA,
            "kv_tipo": kv_type, "suggerimento_kv": suggerimento_kv(modelli, valutati, hw, kv_type)}


COMPITI_JSON = ("sicurezza_analisi", "rapporto")      # vivono di risposte vincolate a uno schema


def _bocciato(prova: dict | None, compito: str) -> str:
    """Perché la prova di avvio (prova_avvio.py) sconsiglia il modello per `compito`, o "". La lentezza non
    conta: il modello funziona, e decidere se ne vale la pena spetta ai punteggi. Nemmeno gli strumenti:
    dove servono c'è un ripiego testuale."""
    if not prova:
        return ""
    if prova["esito"] == "non_parte":
        return "nella prova di avvio questo modello non è partito"
    massima, serve = prova.get("finestra_max"), CONTESTO_COMPITO[compito]
    if massima and massima < serve:
        return f"nella prova di avvio questo modello è partito solo fino a {massima} token, e qui ne servono {serve}"
    if prova.get("json") is False and compito in COMPITI_JSON:
        return "nella prova di avvio questo modello non ha rispettato i formati richiesti"
    return ""


# ---------- calibrazione locale: il consiglio misurato sulla macchina dell'utente ----------
# Le micro-prove di calibrazione.py danno, per ogni modello provato, un punteggio per compito.
# Qui entrano nel routing SENZA toccare la gerarchia: catalogo_utente.json resta Priorità 1,
# i modelli non calibrati si comportano esattamente come prima, e il riordino avviene solo
# ALL'INTERNO dello stesso livello di adattamento alla memoria (un calibrato ottimo che gira
# sulla CPU non passa mai davanti a uno che sta tutto in VRAM: lì decide la macchina, non la prova).
ETICHETTE_PROVE = {"json": "JSON", "codice": "codice", "fedelta": "fedeltà"}
ETICHETTE_LUNGHE = {"documento": "documento lungo", "strumenti": "più passi"}


def taglia_utile(m: dict, analisi: dict | None = None) -> float:
    """La «capacità» del modello per il tie-breaker della calibrazione: la dimensione reale dei pesi
    in byte, che è il dato che il server dichiara davvero. I motori compatibili OpenAI non la
    dichiarano: lì si ripiega sui miliardi di parametri letti dal nome (`analizza_tag`), convertiti
    nella stessa scala così i due valori restano confrontabili. 0 se non si sa nulla."""
    d = m.get("dimensione")
    if isinstance(d, (int, float)) and not isinstance(d, bool) and d > 0:
        return float(d)
    t = (analisi or {}).get("taglia")
    return float(t) * 1e9 if isinstance(t, (int, float)) and not isinstance(t, bool) and t > 0 else 0.0


def digest_installato(m: dict) -> str:
    """Il digest Ollama del modello installato, che lo scheletro mette in `info` come
    «verice.digest» (da /api/tags). Vuoto sui motori compatibili OpenAI, che non lo espongono."""
    info = m.get("info") or {}
    d = info.get("verice.digest")
    return d if isinstance(d, str) else ""


def _calibrati(modelli: list[dict], calibrazione: dict | None) -> dict:
    """{nome installato: (punteggi per compito, tok/s, voce, prove lunghe valide)} per i soli modelli con una
    calibrazione valida: una voce stantia (digest cambiato, cioè pesi diversi da quelli provati) non conta."""
    if not calibrazione:
        return {}
    from . import calibrazione as cal           # import qui: hardware non dipende da calibrazione
    fuori = {}
    for m in modelli:
        v = calibrazione.get(cal.normalizza(m["nome"]))
        if not cal.ha_prove(v) or cal.e_stantia(v, digest_installato(m)):
            continue
        tok = v.get("tok_s")
        digest = digest_installato(m)
        fuori[m["nome"]] = (cal.punteggi_per_compito(v, digest),
                            tok if isinstance(tok, (int, float)) and not isinstance(tok, bool) else None, v,
                            cal.prove_lunghe_di(v, digest))
    return fuori


def _testo_calibrazione(compito: str, voce: dict, tok_s: float | None, lunghe: dict | None = None) -> str:
    """La riga leggibile della Modalità avanzata: «calibrato: codice 100%, JSON 100%, 44 tok/s».
    Nomina le prove che pesano davvero su QUESTO compito, dalla più importante."""
    from . import calibrazione as cal
    pesi = cal.PESI.get(compito) or cal.PESI["chat"]
    parti = []
    for nome, _peso in sorted(pesi.items(), key=lambda x: -x[1]):
        if nome == "velocita":
            continue
        valore = voce.get(nome)
        if isinstance(valore, (int, float)) and not isinstance(valore, bool):
            parti.append(f"{ETICHETTE_PROVE.get(nome, nome)} {valore:.0f}%")
    usata = cal.prova_lunga_usata(lunghe or {}, compito)
    if usata is not None:
        e = lunghe[usata]
        quante = e.get("esecuzioni")
        mediana = f" (mediana di {quante})" if isinstance(quante, int) and quante > 1 else ""
        parti.append(f"{ETICHETTE_LUNGHE[(cal.PESI_LUNGHI.get(compito) or cal.PESI_LUNGHI['chat'])[0]]} "
                     f"{e['punteggio']:.0f}%{mediana}")
    if tok_s:
        parti.append(f"{tok_s:.0f} tok/s")
    return "calibrato: " + ", ".join(parti) if parti else "calibrato"


def _parita(voci: list[dict]) -> list[dict] | None:
    """Il gruppo «a pari merito» fra i candidati calibrati, o None se non c'è.

    Pari merito = punteggio entro MARGINE_PARITA dal migliore (le micro-prove sono brevi: qualche
    punto non vuol dire nulla) e tutti fluidi allo stesso modo, cioè tutti sopra SOGLIA_FLUIDA tok/s
    oppure nessuno misurato. Se le taglie sono tutte uguali non c'è niente da dirimere: None, e a
    decidere resta il criterio di sempre (punteggio, poi tok/s)."""
    from . import calibrazione as cal
    migliore = max(x["punteggio"] for x in voci)
    gruppo = [x for x in voci if migliore - x["punteggio"] <= cal.MARGINE_PARITA]
    if len(gruppo) < 2 or len({x["taglia"] for x in gruppo}) < 2:
        return None
    tok = [x["tok"] for x in gruppo]
    fluidi = all(t is not None and t >= cal.SOGLIA_FLUIDA for t in tok) or all(t is None for t in tok)
    return gruppo if fluidi else None


def _voto_lungo(lunghe: dict, compito: str) -> float | None:
    from . import calibrazione as cal
    return cal.voto_lungo(lunghe, compito)


def _in_ordine(voci: list[dict]) -> tuple[dict, list[dict] | None, object]:
    """(il primo, il gruppo a pari merito, la chiave con cui si è ordinato). A pari merito e pari fluidità:
    prima la taglia, poi i tok/s, poi l'ordine del catalogo. Altrimenti punteggio, tok/s, ordine."""
    gruppo = _parita(voci)
    if gruppo is not None:
        def chiave(x):
            return (-x["taglia"], -(x["tok"] or 0.0), x["i"])
    else:
        def chiave(x):
            return (-x["punteggio"], -(x["tok"] or 0.0), x["i"])
    return min(gruppo or voci, key=chiave), gruppo, chiave


def _batte_senza_velocita(a: dict, b: dict) -> bool:
    """Vero se `a` viene prima di `b` quando solo uno dei due ha la prova lunga: contano le micro-prove, che
    hanno entrambi, e la velocità no. Così un modello non provato a fondo non passa davanti a uno provato solo
    perché è più rapido."""
    from . import calibrazione as cal
    if abs(a["breve"] - b["breve"]) > cal.MARGINE_PARITA:
        return a["breve"] > b["breve"]
    if a["taglia"] != b["taglia"]:
        return a["taglia"] > b["taglia"]
    return a["lungo"] is not None


def _scelta_calibrata(candidati: list[tuple], scelta: dict, voce_scelta: tuple, compito: str,
                      calibrati: dict, ignoti: dict, personalizzati, taglie: dict | None = None) -> tuple[dict, tuple]:
    """(scelta, voce) dopo la calibrazione locale. `candidati` = [(indice nell'ordine, voce,
    valutazione)] ammessi allo stesso passo di memoria. `taglie`: nome → `taglia_utile`.

    Gerarchia, nell'ordine:
    1. un compito con l'ordine scelto a mano in catalogo_utente.json non si tocca mai;
    2. si confrontano solo i candidati allo STESSO livello di memoria della scelta standard;
    3. a pari merito (vedi `_parita`) decide la capacità del modello, non la velocità: un 4B da
       70 tok/s non deve battere un 12B da 35 tok/s che le prove giudicano uguale. Solo dopo
       vengono i tok/s e l'ordine del catalogo;
    4. fuori dalla parità (scarto oltre MARGINE_PARITA, o uno dei due sotto SOGLIA_FLUIDA) vince
       come prima il punteggio più alto, poi i tok/s reali;
    5. fra modelli fuori catalogo (il caso che l'euristica dei nomi non sa decidere: due modelli
       sconosciuti di pari taglia) la misura decide da sola;
    6. fra modelli del catalogo serve un vantaggio oggettivo (MARGINE_SCAVALCO);
    7. un calibrato non scavalca mai uno mai provato, a meno che siano entrambi fuori catalogo e
       il calibrato abbia davvero superato le prove (SOGLIA_PROMOZIONE);
    8. fra un modello con la prova lunga di questo compito e uno senza, la velocità non conta: il migliore
       dei primi e il migliore dei secondi si confrontano solo sulle micro-prove (_batte_senza_velocita)."""
    from . import calibrazione as cal
    if compito in personalizzati:
        return scelta, voce_scelta
    taglie = taglie or {}
    livello = _ORDINE_DOVE[scelta["dove"]]
    voci = []
    for i, voce, v in candidati:
        dati = calibrati.get(v["nome"])
        if dati is None or _ORDINE_DOVE[v["dove"]] != livello:
            continue
        punteggio = dati[0].get(compito)
        if punteggio is None:
            continue
        voci.append({"punteggio": punteggio, "tok": dati[1], "taglia": taglie.get(v["nome"]) or 0.0,
                     "i": i, "voce": voce, "v": v, "cal": dati[2], "lunghe": dati[3],
                     "breve": cal.punteggio_compito(dati[2], compito, velocita=False)})
    if not voci:
        return scelta, voce_scelta
    # La prova a 32K conta solo se ce l'hanno tutti quelli che hanno una prova lunga: voti presi su testi
    # diversi non si confrontano.
    con_32k = all((x["lunghe"].get("documento_32k") or {}).get("punteggio") is not None
                  for x in voci if cal.voto_lungo(x["lunghe"], compito) is not None)
    for x in voci:
        x["lungo"] = cal.voto_lungo(x["lunghe"], compito, con_32k)
        x["punteggio"] = cal.punteggio_compito(x["cal"], compito, x["lungo"])
    gruppi = [g for g in ([x for x in voci if x["lungo"] is not None], [x for x in voci if x["lungo"] is None]) if g]
    primi = [_in_ordine(g)[0] for g in gruppi]
    if len(primi) == 2 and _batte_senza_velocita(primi[1], primi[0]):
        primi.reverse()
    base = next((x for x in voci if x["v"]["nome"] == scelta["nome"]), None)

    def promosso(x) -> bool:
        entrambi_fuori = scelta["nome"] in ignoti and x["v"]["nome"] in ignoti
        if base is None:
            return entrambi_fuori and x["punteggio"] >= cal.SOGLIA_PROMOZIONE
        if (x["lungo"] is None) != (base["lungo"] is None):
            return _batte_senza_velocita(x, base) if entrambi_fuori else \
                x["breve"] >= base["breve"] + cal.MARGINE_SCAVALCO
        if not entrambi_fuori:
            return x["punteggio"] >= base["punteggio"] + cal.MARGINE_SCAVALCO
        # Stesso criterio con cui i candidati sono ordinati, tie-breaker compreso. Se la scelta standard è
        # fuori dal gruppo a pari merito, con lei il confronto torna al punteggio.
        _primo, gruppo, chiave = _in_ordine(next(g for g in gruppi if any(y is x for y in g)))
        if gruppo is not None and not any(y is base for y in gruppo):
            return (x["punteggio"], x["tok"] or 0.0) > (base["punteggio"], base["tok"] or 0.0)
        return chiave(x) < chiave(base)

    for x in primi:
        if x is base:
            return scelta, voce_scelta
        if promosso(x):
            return x["v"], (x["voce"][0], x["voce"][1], "calibrato")
    return scelta, voce_scelta


def _ammesso(v: dict, soglia: str, moe: tuple | None = None, *, mem_esatta: float | None = None,
             budget_comodo: float | None = None) -> bool:
    if soglia == "comodo":
        return v["dove"] == "gpu" and mem_esatta is not None and budget_comodo is not None and mem_esatta <= budget_comodo
    moe = MOE_POCHI_ATTIVI if moe is None else moe
    if soglia == "gpu" and v["dove"] in ("moe_offload", "mista") and moe and any(_prefisso_corrisponde(v["nome"], p) for p in moe):
        return True
    return _ORDINE_DOVE[v["dove"]] <= _ORDINE_DOVE[soglia]


def _variante_di(nome: str, tag: str) -> bool:
    """`nome` installato è `tag` o una sua variante (`…:latest`, `…-t1`, Modelfile derivati)."""
    return nome == tag or nome.startswith(tag + "-") or nome == tag + ":latest"


_MOTIVO_DOVE = {
    "gpu": "Su questo computer lavora tutto sulla scheda video: risposte rapide.",
    "moe_offload": "Su questo computer usa insieme la scheda video e la memoria, nel modo adatto a questo modello.",
    "mista": "Su questo computer lavora in parte sulla scheda video e in parte sul processore.",
    "cpu": "Su questo computer lavora sul processore: funziona, ma le risposte sono più lente.",
    "non_entra": "Attenzione: questo computer potrebbe non avere memoria sufficiente per usarlo.",
}


def _adattamento_catalogo(voce: dict, memoria_gib: float, hw: dict, esperti_in_ram: bool) -> dict:
    """adattamento() di un modello del catalogo non ancora installato."""
    return adattamento(memoria_gib, hw, ripartizione_moe(voce["byte"], voce["info"], voce.get("parametri_b"),
                                                         voce.get("parametri_attivi_b")) if esperti_in_ram else None)


def modello_da_scaricare(hw: dict, installati: list[str], kv_type: str = "f16", cat: dict | None = None,
                         esperti_in_ram: bool = False) -> dict:
    """Il modello della libreria di Ollama da proporre per questa macchina.

    Per la fascia si prende, in CONSIGLIATI_FASCIA, il primo che alla finestra della chat
    (8k) gira come la chat lo vorrebbe: T3 il 26B-A4B se entra almeno misto, altrimenti il
    12b; T2 il 12b solo se entra tutto in VRAM, altrimenti e4b; T1 e T0 e4b. Se nessuno gira come
    si vorrebbe, quello che almeno gira e legge meno memoria per token. `da_scaricare`
    è falso se uno dei consigliati della fascia (o una sua variante) è già installato.
    La memoria è stimata come in `consiglia`, con i metadati del catalogo. `esperti_in_ram`: il
    motore che lo scaricherà sa tenere in RAM i soli esperti (motori.esperti_in_ram)."""
    cat = _cat(cat)
    scaricabili = cat["download"]
    codice = fascia(hw)["codice"]
    candidati = cat["consigliati"][codice]
    finestra = CONTESTO_COMPITO["chat"]
    scelta, dove, provati = None, None, []
    for tag in candidati:
        voce = scaricabili[tag]
        mem, _ = memoria_modello(tag, voce["byte"], voce["info"], finestra, kv_type)
        dove = _adattamento_catalogo(voce, mem, hw, esperti_in_ram)["dove"]
        provati.append((dove == "non_entra", mem if dove == "non_entra" else _attivi(voce), len(provati), tag, dove))
        if _ammesso({"nome": tag, "dove": dove}, "gpu" if codice in ("T2", "T3") else "cpu", cat["moe"]):
            scelta = tag
            break
    else:
        *_, scelta, dove = min(provati)
    installato = next((n for n in installati for tag in candidati if _variante_di(n, tag)), None)
    # Parole semplici: la scheda di benvenuto della Modalità standard non parla di VRAM.
    motivo = (scaricabili[scelta]["motivo"] + " " + _MOTIVO_DOVE.get(dove, "")).strip()
    voce = scaricabili[scelta]
    return {"fascia": codice, "modello": scelta, "nome": voce["nome"], "byte": voce["byte"], "dove": dove,
            "motivo": motivo, "consigliati": list(candidati), "installato": installato,
            "da_scaricare": installato is None}


QUOTA_RAM_LIBERA = 0.90              # del libero di adesso: il resto lo prende Verice mentre il modello si carica
AVVISO_RAM_LIBERA = "Chiudi qualche applicazione per liberare RAM prima di avviarlo."
# GB letti dalla RAM per ogni token fino ai quali sul processore la risposta scorre: l'e4b ne legge
# circa 3,3 e nella sonda del 5/12 scriveva 10,5 token/s, il 12b 8 e ne scriveva 5,4. Giudizio su due misure.
GB_ATTIVI_CPU_VELOCE = 3.5


def gb_attivi(dimensione_gb: float, parametri_b: float | None = None, parametri_attivi_b: float | None = None) -> float:
    """GB letti dalla RAM per generare un token: tutto il file per un modello denso, la quota dei
    parametri attivi per un MoE (o per gli E2B/E4B, che a ogni token ne usano una parte)."""
    if not parametri_b or not parametri_attivi_b:
        return dimensione_gb
    return dimensione_gb * min(1.0, parametri_attivi_b / parametri_b)


def _attivi(voce: dict) -> float:
    return gb_attivi(voce["byte"] / 1e9, voce.get("parametri_b"), voce.get("parametri_attivi_b"))


def _solo_cpu(hw: dict) -> bool:
    return not hw.get("memoria_unificata") and fascia(hw)["codice"] in ("T0", "T1")


def budget_ram_libera(hw: dict) -> float | None:
    """Sulle macchine solo CPU, i GiB in cui un modello deve stare ADESSO, se sono meno di quelli
    che la RAM montata farebbe sperare; None se la RAM libera non è il limite o non si conosce."""
    libera, utile = hw.get("ram_libera_gib"), ram_utile(hw)
    if not _solo_cpu(hw) or libera is None or utile is None or libera >= utile:
        return None
    return libera * QUOTA_RAM_LIBERA


def _tag_dei_prefissi(cat: dict, prefissi: list[str]) -> list[str]:
    """I tag del catalogo nell'ordine di un elenco di preferenze."""
    tag = []
    for p in prefissi:
        tag += [m["tag"] for m in cat["modelli"] if _prefisso_corrisponde(m["tag"], p) and m["tag"] not in tag]
    return tag


def _capacita(voce: dict, compito: str = "chat") -> float:
    """Per dire quale fra due modelli è «più capace»: il punteggio dei benchmark pubblici se il
    catalogo lo porta, altrimenti il peso del file."""
    punteggi = (voce.get("benchmark") or {}).get("punteggi") or {}
    return punteggi[compito] if compito in punteggi else voce["byte"] / 1e12


def _opzioni(scelta: str, adatti: list[str], cat: dict, memoria: dict[str, float]) -> list[dict]:
    """Fino a 3 alternative, la proposta per prima. Le etichette dicono solo cose vere: «Più capace»
    e «Più leggero» compaiono se un altro modello lo è davvero rispetto alla proposta."""
    voci = cat["download"]
    altri = [t for t in adatti if t != scelta]
    capace = max(altri, key=lambda t: _capacita(voci[t]), default=None)
    if capace and _capacita(voci[capace]) <= _capacita(voci[scelta]):
        capace = None
    leggero = min((t for t in altri if t != capace), key=memoria.get, default=None)
    if leggero and memoria[leggero] >= memoria[scelta]:
        leggero = None
    mezzo = next((t for t in altri if t not in (capace, leggero)), None)
    prima = "Consigliato rapido" if _attivi(voci[scelta]) <= GB_ATTIVI_CPU_VELOCE else "Consigliato"
    scelte = [(scelta, prima), (mezzo, "Equilibrato"), (capace, "Più capace"), (leggero, "Più leggero")]
    return [{"modello": t, "nome": voci[t]["nome"], "etichetta": e, "byte": voci[t]["byte"],
             "memoria_gib": round(memoria[t], 1), "consigliato": t == scelta} for t, e in scelte if t][:3]


def suggerisci_primo_modello(hw: dict, installati: list[str], kv_type: str = "f16", cat: dict | None = None,
                             esperti_in_ram: bool = False) -> dict:
    """La proposta di primo avvio: modello_da_scaricare, corretta con la RAM libera di adesso.

    Su una macchina solo CPU con meno RAM libera di quella teorica (un PC da 16 GB con il browser
    aperto ne ha 6, non 12) vale il primo di preferenze_cpu che sta in QUOTA_RAM_LIBERA del libero;
    se non ci sta nessuno, il più leggero, con «avviso». Con una GPU o la memoria unificata la
    proposta resta quella della fascia. In più rispetto a modello_da_scaricare: «memoria_gib»,
    «avviso» (vuoto se non serve) e «consigliati» = fino a 3 opzioni (vedi _opzioni)."""
    cat = _cat(cat)
    base = modello_da_scaricare(hw, installati, kv_type, cat, esperti_in_ram)
    voci = cat["download"]
    dove_gira = lambda t: _adattamento_catalogo(voci[t], memoria[t], hw, esperti_in_ram)["dove"]
    finestra = CONTESTO_COMPITO["chat"]
    memoria = {t: memoria_modello(t, v["byte"], v["info"], finestra, kv_type)[0] for t, v in voci.items()}
    codice, avviso, scelta = base["fascia"], "", base["modello"]
    if _solo_cpu(hw):
        # Le due fasce senza GPU si guardano insieme: con poca RAM libera un T1 è, adesso, un T0.
        candidati = [t for t in _tag_dei_prefissi(cat, cat["preferenze_cpu"]["chat"])
                     if voci[t].get("fascia_minima") in (None, "T0", "T1")]
        candidati += [t for f in (codice, "T0", "T1") for t in cat["consigliati"][f] if t not in candidati]
        candidati = list(dict.fromkeys(candidati))
        budget = budget_ram_libera(hw)
        adatti = [t for t in candidati if memoria[t] <= (ram_utile(hw) or 0.0 if budget is None else budget)]
        if budget is not None or not adatti:
            scelta = adatti[0] if adatti else min(candidati, key=memoria.get)
            avviso = "" if adatti or not hw.get("ram_gib") else AVVISO_RAM_LIBERA
    else:
        candidati = list(cat["consigliati"][codice])
        adatti = [t for t in candidati if _ammesso({"nome": t, "dove": dove_gira(t)}, "gpu" if codice in ("T2", "T3") else "cpu", cat["moe"])]
    dove = dove_gira(scelta)
    installato = next((n for n in installati for t in candidati if _variante_di(n, t)), None)
    voce = voci[scelta]
    return {**base, "modello": scelta, "nome": voce["nome"], "byte": voce["byte"], "dove": dove,
            "motivo": (voce["motivo"] + " " + _MOTIVO_DOVE.get(dove, "")).strip(),
            "memoria_gib": round(memoria[scelta], 1), "avviso": avviso,
            "consigliati": _opzioni(scelta, adatti, cat, memoria),
            "installato": installato, "da_scaricare": installato is None}


COMPITI_VETRINA = {"chat": "chat", "codice": "codice", "sicurezza_analisi": "sicurezza", "sicurezza_report": "sicurezza",
                   "rapporto": "documenti"}
_ORDINE_COMPATIBILITA = {"gpu": 0, "cpu_veloce": 0, "moe_offload": 1, "mista": 2, "cpu": 2, "poca_ram": 3, "non_entra": 4}


def _compatibilita(dove: str, memoria_gib: float, voce: dict, libera: float | None) -> str:
    if dove != "cpu":
        return dove
    if libera is not None and memoria_gib > libera:
        return "poca_ram"
    return "cpu_veloce" if _attivi(voce) <= GB_ATTIVI_CPU_VELOCE else "cpu"


def vetrina_catalogo(hw: dict, installati: list[str], kv_type: str = "f16", cat: dict | None = None,
                     esperti_in_ram: bool = False) -> list[dict]:
    """Tutti i modelli del catalogo come li mostra «Catalogo dei modelli»: prima il consigliato,
    poi quelli per questo PC, poi gli altri. La memoria è quella della finestra interattiva (8k):
    a 32k un modello da 3 GB sembrerebbe non entrare in un portatile su cui la chat gira bene.

    «compatibilita»: gpu, moe_offload, mista, cpu_veloce, cpu, poca_ram (entra nella RAM montata ma non in
    quella libera adesso), non_entra. «per_questo_pc»: gira, e il catalogo non lo riserva a una
    fascia superiore (un 27B denso sul processore entra in 32 GB, ma non è un consiglio)."""
    cat = _cat(cat)
    codice = fascia(hw)["codice"]
    consigliato = suggerisci_primo_modello(hw, [], kv_type, cat, esperti_in_ram)["modello"]
    libera = budget_ram_libera(hw)
    ordine = _tag_dei_prefissi(cat, cat["preferenze_cpu" if _solo_cpu(hw) else "preferenze"]["chat"])
    per_compito = {c: set(_tag_dei_prefissi(cat, list(_prefissi_compito(cat, c)))) for c in COMPITI_CATALOGO}
    righe = []
    for tag, voce in cat["download"].items():
        prefisso = next(m["prefisso"] for m in cat["modelli"] if m["tag"] == tag)
        mem, provenienza = memoria_modello(tag, voce["byte"], voce["info"], CONTESTO_COMPITO["chat"], kv_type)
        dove = _adattamento_catalogo(voce, mem, hw, esperti_in_ram)["dove"]
        compiti = {COMPITI_VETRINA[c] for c in COMPITI_CATALOGO if tag in per_compito[c] or c in voce["ruoli"]}
        minima = voce.get("fascia_minima")
        righe.append({
            "tag": tag, "nome": voce["nome"], "famiglia": voce["famiglia"], "descrizione": voce["descrizione"],
            "compiti": [c for c in ("chat", "codice", "sicurezza", "documenti") if c in compiti] or ["chat"],
            "byte": voce["byte"], "memoria_gib": round(mem, 1), "memoria_provenienza": provenienza, "dove": dove,
            "compatibilita": _compatibilita(dove, mem, voce, libera), "fascia_minima": minima,
            # I MoE ammessi «misti» vanno bene anche una fascia sotto: su T2 emulata il 26B è misurato.
            # Con gli esperti in RAM la fascia non conta: il calcolo su questa macchina è già fatto.
            "per_questo_pc": (dove in DOVE_GIRA and (minima is None or minima <= codice)
                              or dove in ("gpu", "mista") and prefisso in cat["moe"] or dove == "moe_offload"),
            "consigliato": tag == consigliato, "benchmark": voce.get("benchmark"),
            "installato": next((n for n in installati if _variante_di(n, tag) or _prefisso_corrisponde(n, prefisso)), None)})
    return sorted(righe, key=lambda r: (not r["consigliato"], not r["per_questo_pc"],
                                        _ORDINE_COMPATIBILITA.get(r["compatibilita"], 4),
                                        ordine.index(r["tag"]) if r["tag"] in ordine else len(ordine), r["byte"]))


# Ricerche pronte sotto il campo di Hugging Face: famiglie che su quella fascia hanno taglie adatte.
RICERCHE_CPU = ("qwen3.5 2b", "granite 4.2", "nemotron 4b", "gemma 4")
RICERCHE_GPU = ("qwen3.5", "gemma 4", "devstral")


def ricerche_rapide(hw: dict) -> list[str]:
    return list(RICERCHE_CPU if fascia(hw)["codice"] in ("T0", "T1") else RICERCHE_GPU)


def catalogo_compatibile(hw: dict, installati: list[str], kv_type: str = "f16", cat: dict | None = None,
                         esperti_in_ram: bool = False) -> list[dict]:
    """Modelli del catalogo non ancora installati (né in una variante) che su questa macchina
    girano almeno sulla CPU, valutati alla finestra della chat (8k), nell'ordine del catalogo.
    Per la Modalità avanzata: la standard propone un solo modello (`modello_da_scaricare`)."""
    cat = _cat(cat)
    finestra = CONTESTO_COMPITO["chat"]
    voci = []
    for tag, voce in cat["download"].items():
        prefisso = next(m["prefisso"] for m in cat["modelli"] if m["tag"] == tag)
        if any(_variante_di(n, tag) or _prefisso_corrisponde(n, prefisso) for n in installati):
            continue
        mem, provenienza = memoria_modello(tag, voce["byte"], voce["info"], finestra, kv_type)
        dove = _adattamento_catalogo(voce, mem, hw, esperti_in_ram)["dove"]
        if dove not in DOVE_GIRA:
            continue
        voci.append({"tag": tag, "nome": voce["nome"], "famiglia": voce["famiglia"], "descrizione": voce["descrizione"],
                     "ruoli": voce["ruoli"], "byte": voce["byte"], "dove": dove, "memoria_gib": round(mem, 1),
                     "memoria_provenienza": provenienza})
    return voci


def suggerimento_kv(modelli: list[dict], valutati: list[dict], hw: dict, kv_type: str) -> dict | None:
    """Se la cache è f16 e qualche modello gira «misto», il modo pratico di ridurre la
    memoria: cache q8_0 (circa metà della f16). Dice anche quali modelli, secondo la stima,
    entrerebbero allora tutti in VRAM. None se non serve."""
    if kv_type != "f16":
        return None
    misti = [v["nome"] for v in valutati if v["dove"] == "mista"]
    if not misti:
        return None
    con_q8 = {v["nome"]: v["dove"] for v in _valuta(modelli, hw, FINESTRA_STIMA, "q8_0")}
    return {"misti": misti, "in_vram_con_q8_0": [n for n in misti if con_q8.get(n) == "gpu"],
            "variabili": {"OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_KV_CACHE_TYPE": "q8_0"},
            "comandi": comandi_kv(hw.get("sistema"))}


def modello_per_compito(consiglio: dict, compito: str) -> dict | None:
    """Il modello che la Modalità standard usa per un compito, da `consiglia()`.

    1. quello consigliato per il compito (preferenze + adattamento alla macchina);
    2. se le preferenze non contengono nessun modello installato: il più grande che
       gira (i valutati sono già ordinati per dove gira, poi per memoria decrescente);
    3. se nessuna dimensione è nota (LM Studio e llama.cpp non la dichiarano): il primo
       di dimensione sconosciuta. Mai uno che «non_entra».
    4. se è installato un solo modello, quello, anche se secondo la stima non entra: meglio
       provarlo che bloccare l'utente (la nota lo avverte).
    Un compito sconosciuto (manifest di un vestito più nuovo dello scheletro) vale «chat».
    Ogni ripiego lo dice nella nota: una scelta non misurata non deve sembrarlo."""
    if compito not in PREFERENZE:
        compito = "chat"
    for c in consiglio.get("compiti", []):
        if c["compito"] == compito and c["modello"]:
            return {"nome": c["modello"], "dove": c["dove"], "misurato": c["misurato"], "nota": c["nota"]}
    # Embedding, reranker e simili non rispondono: mai come ripiego, nemmeno se sono i più grandi.
    valutati = [v for v in consiglio.get("modelli", []) if not v.get("escluso_dal_routing")]
    for v in valutati:
        if v["dove"] in DOVE_GIRA:
            return {"nome": v["nome"], "dove": v["dove"], "misurato": False,
                    "nota": "Nessun modello fra quelli preferiti per questo compito: scelto il più grande che gira "
                            "su questo computer. Non misurato."}
    for v in valutati:
        if v["dove"] == "sconosciuto":
            return {"nome": v["nome"], "dove": "sconosciuto", "misurato": False,
                    "nota": "Il server non dichiara la dimensione del modello: scelto senza poter verificare che "
                            "entri in memoria."}
    if len(valutati) == 1:
        v = valutati[0]
        return {"nome": v["nome"], "dove": v["dove"], "misurato": False,
                "nota": "È l'unico modello installato: lo uso anche se secondo la stima potrebbe non entrare in "
                        "memoria. Se è troppo lento, installane uno più piccolo."}
    return None


def _base(nome: str) -> str:
    """Il modello senza varianti: «gemma4:12b-t2» e «gemma4:12b» hanno gli stessi pesi."""
    return nome.split("-")[0] if ":" in nome.split("-")[0] else nome


def secondo_modello(consiglio: dict, compito: str, principale: str, installati: list[str], hw: dict,
                    memoria: dict[str, float | None], sequenziale: bool = False, cat: dict | None = None) -> dict | None:
    """Un secondo modello per `compito`, indipendente dal `principale` (pesi diversi). `installati`
    = i modelli dello stesso server; `memoria` = nome → GiB stimati alla finestra del compito.

    - Prima quelli che stanno in memoria INSIEME al principale (somma delle stime entro
      `budget_memoria(hw)`): nessuno dei due va scaricato o spostato in parte sulla CPU.
      «insieme»: True.
    - Con `sequenziale` (solo dove lo scheletro può scaricare un modello, cioè Ollama), se nessuno
      sta insieme al principale: uno che entra DA SOLO nel budget. Va usato dopo aver finito con
      il principale e averlo scaricato. «insieme»: False.
    In ciascun gruppo l'ordine è: le PREFERENZE del compito, poi gli altri dal più grande.
    None se non ce n'è uno."""
    preferenze = _cat(cat)["preferenze"]
    if compito not in preferenze:
        compito = "chat"
    budget = budget_memoria(hw)
    m_principale = memoria.get(principale)
    if not budget or (m_principale is None and not sequenziale):
        return None
    esclusi = {v["nome"] for v in (consiglio or {}).get("modelli") or []
               if isinstance(v, dict) and v.get("escluso_dal_routing")}
    indipendenti = [n for n in installati if _base(n) != _base(principale) and memoria.get(n) is not None
                    and n not in esclusi and not escluso_dal_routing(n)]
    insieme = [n for n in indipendenti if m_principale is not None and m_principale + memoria[n] <= budget]
    da_solo = [n for n in indipendenti if memoria[n] <= budget] if sequenziale else []
    candidati = insieme or da_solo
    if not candidati:
        return None
    ordine = {}
    for i, pref in enumerate(preferenze[compito]):
        for n in candidati:
            if _prefisso_corrisponde(n, pref) and n not in ordine:
                ordine[n] = (i, len(n))
    scelto = min(candidati, key=lambda n: ordine.get(n, (len(preferenze[compito]), -memoria[n])))
    if insieme:
        nota = (f"{scelto} sta in memoria insieme a {principale} "
                f"(~{m_principale + memoria[scelto]:.1f} GiB su {budget:.1f} disponibili, stima).")
    else:
        nota = (f"{scelto} non sta in memoria insieme a {principale}, ma entra da solo "
                f"(~{memoria[scelto]:.1f} GiB su {budget:.1f} disponibili, stima): si usa dopo, scaricando {principale}.")
    return {"nome": scelto, "memoria_gib": round(memoria[scelto], 1), "preferito": scelto in ordine,
            "insieme": bool(insieme), "nota": nota}


def _nome_banco(nome: str) -> str:
    n = nome.strip().lower()
    return n[: -len(":latest")] if n.endswith(":latest") else n


def _banco_di(scelta: dict, compito: str, modelli: list[dict]) -> dict | None:
    """La voce del banco di riferimento per `compito` del modello scelto, o None. Nome esatto (senza «:latest»),
    non per prefisso: un'altra quantizzazione ha pesi diversi. Se il digest installato si conosce deve
    cominciare con l'impronta dei pesi misurati."""
    nome = _nome_banco(scelta["nome"])
    m = next((x for x in modelli if x["nome"] == scelta["nome"]), None)
    digest = digest_installato(m) if m else ""
    return next((e for e in EVIDENZE if e.get("prova") == "banco" and e["compito"] == compito
                 and _nome_banco(e["modello"]) == nome and (not digest or digest.startswith(e["impronta"]))), None)


def _frase_banco(banco: dict, tua: str) -> str:
    dove = f"{banco['dove_breve']}, {banco['fascia']}"
    testo = (f"Sul banco di riferimento ({dove}), {_NOMI_PROVA_BANCO[banco['prova_lunga']]}: "
             f"{_num_it(banco['voto'])} su 100, da {_num_it(banco['minimo'])} a {_num_it(banco['massimo'])} in "
             f"{banco['esecuzioni']} varianti")
    testo += "" if banco["fascia"] == tua else f", non sulla tua fascia ({tua})"
    return testo + ". Sono prove, non un lavoro completo."


def _nota(scelta, prove, tua: str, fuori_catalogo: bool = False, banco: dict | None = None) -> str:
    """Le esecuzioni si contano sulla fascia dell'utente: sommare fasce diverse farebbe
    sembrare ripetuta una misura che su ogni fascia è stata fatta una volta sola. `banco`: la voce del banco
    di riferimento, che aggiunge una frase ma non rende «misurato» il compito."""
    testo = _nota_misure(scelta, prove, tua, fuori_catalogo)
    return f"{testo} {_frase_banco(banco, tua)}" if scelta and banco else testo


def _nota_misure(scelta, prove, tua: str, fuori_catalogo: bool) -> str:
    if not scelta:
        return "Nessun modello installato gira su questo computer per questo compito."
    if not prove and fuori_catalogo:
        return ("Modello fuori catalogo: scelto in base a famiglia, versione, taglia e specializzazione lette dal "
                "nome e dai metadati. Non misurato.")
    if not prove:
        return "Scelta per dimensione e ordine di preferenza: su questo compito il modello non è misurato."
    qui = sum(p["esecuzioni"] for p in prove if p["fascia"] == tua)
    altrove = sorted({p["fascia"] for p in prove if p["fascia"] != tua})
    if not qui:
        return f"Misurato solo su {', '.join(altrove)}, non sulla tua fascia ({tua}): i risultati qui possono differire."
    testo = f"Misurato sulla tua fascia ({tua}): {qui} esecuzion{'i' if qui > 1 else 'e'}"
    testo += "" if qui > 1 else ", che da sola non basta a concludere"
    return testo + (f"; anche su {', '.join(altrove)}." if altrove else ".")
