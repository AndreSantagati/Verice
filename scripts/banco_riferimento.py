#!/usr/bin/env python3
"""
Banco di riferimento: prova di avvio e prove lunghe sui modelli installati, con i risultati pubblicabili.

Perché: nella CI non ci sono schede video, quindi le misure vere si fanno sulle macchine dell'autore. Protocollo
e comandi: docs/misure/riferimento/README.md.

- Le esecuzioni sono varianti della stessa prova (prove_lunghe.VARIANTI), non ripetizioni: a temperatura 0 lo
  stesso testo ridà lo stesso voto, e tre copie uguali sembrerebbero una conferma senza esserlo.
- Un altro programma che usa Ollama falsa i tempi: il modello si ricarica a ogni chiamata. Lo script se ne
  accorge, rifà l'esecuzione una volta, e se succede ancora segna i tempi come non validi.
- I flag sono quelli veri, letti dal processo che Ollama avvia. Si pubblicano senza percorsi né indirizzi.
- Non scrive nella calibrazione di Verice: la scelta automatica su questo computer non cambia.

Si salva dopo ogni esecuzione; rilanciando lo stesso comando riprende da dove era. Solo libreria standard e
moduli di Verice.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

RADICE_REPO = Path(__file__).resolve().parents[1]
if str(RADICE_REPO / "src") not in sys.path:
    sys.path.insert(0, str(RADICE_REPO / "src"))

from verice import calibrazione, hardware, motori, prova_avvio, prove_lunghe  # noqa: E402

CARTELLA_USCITA = RADICE_REPO / "docs" / "misure" / "riferimento"
VERSIONE_FORMATO = 1
ATTESA_LIBERO_S = 600
PAUSA_S = 10
RICARICA_MS = 1000              # con il modello già in memoria il caricamento dura pochi millisecondi
ETICHETTA = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
MISURE = (                      # chiave, titolo, se è un tempo (e quindi falsato da un altro programma)
    ("documento_16k", "Documento 16K", False),
    ("documento_32k", "Documento 32K", False),
    ("strumenti", "Strumenti", False),
    ("lettura_tok_s", "Lettura, token/s", True),
    ("tok_s", "Scrittura, token/s", True),
    ("caricamento_s", "Caricamento, s", True),
)
VOTI = [m for m in MISURE if not m[2]]


class Fermo(RuntimeError):
    """Non si può continuare; il messaggio dice che cosa fare."""


# ---------- flag del motore e dati personali ----------

PERCORSO_UTENTE = re.compile(r"(?:/Users/|/home/|\b[A-Za-z]:[\\/]{1,2}Users[\\/]{1,2})(?!<utente>)[^/\\\s\"']+", re.I)
_FLAG = re.compile(r"\s(?=--?[A-Za-z])")
_FLAG_DA_TOGLIERE = {"--port", "--host", "--api-key", "--api-key-file"}


def pulisci_flag(comando: str) -> list[str]:
    """I flag di una riga di comando di llama-server, senza eseguibile, percorsi, porte e indirizzi. Dei file
    dei pesi resta l'inizio dell'impronta, che dice quali pesi sono senza dire dove stanno."""
    fuori = []
    for pezzo in _FLAG.split(comando.strip())[1:]:
        nome, _, valore = pezzo.strip().partition(" ")
        nome, uguale, dentro = nome.partition("=")
        valore = (dentro if uguale else valore).strip().strip('"')
        if nome in _FLAG_DA_TOGLIERE:
            continue
        if "/" in valore or "\\" in valore:
            impronta = re.search(r"sha256-([0-9a-f]{12})", valore)
            valore = f"sha256-{impronta.group(1)}" if impronta else "<percorso>"
        fuori.append(f"{nome} {valore}".strip())
    return fuori


def processi_motore(sistema: str | None = None) -> list[str]:
    """Le righe di comando dei llama-server in esecuzione; [] se non si leggono."""
    if (sistema or platform.system()) == "Windows":
        comando = ["powershell", "-NoProfile", "-Command",
                   "Get-CimInstance Win32_Process -Filter \"Name='llama-server.exe'\" | ForEach-Object { $_.CommandLine }"]
    else:
        comando = ["ps", "-axww", "-o", "command="]
    try:
        p = subprocess.run(comando, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [r.strip() for r in p.stdout.splitlines() if "llama-server" in r and " --model " in r]


def flag_per_finestra(finestra: int, righe: list[str]) -> list[str] | None:
    """I flag del processo che ha caricato il modello a `finestra`; None se non si capisce qual è."""
    adatte = [f for f in map(pulisci_flag, righe) if f"-c {finestra}" in f or f"--ctx-size {finestra}" in f]
    return adatte[0] if len(adatte) == 1 else None


def controlla_privato(dati: dict, nomi: list[str] | None = None) -> None:
    """Ferma il salvataggio se nei dati da pubblicare c'è un percorso personale, o il nome dell'utente o del
    computer fuori dalle risposte dei modelli (lì non può arrivare, e una parola comune darebbe un falso allarme)."""
    if PERCORSO_UTENTE.search(json.dumps(dati, ensure_ascii=False).replace("\\\\", "\\")):
        raise Fermo("nei risultati c'è un percorso personale: non salvo niente")
    if nomi is None:
        nomi = [Path.home().name, platform.node().split(".")[0]]
        try:
            nomi.append(getpass.getuser())
        except (OSError, KeyError, ImportError):
            pass
    flag = [e.get("flag") for m in dati["modelli"].values() for e in m["esecuzioni"]]
    esposti = json.dumps([dati["macchina"], dati["hardware"], flag], ensure_ascii=False)
    for nome in {n for n in nomi if n and len(n) > 2}:
        if re.search(rf"(?<!\w){re.escape(nome)}(?!\w)", esposti, re.I):
            raise Fermo("nei risultati c'è il nome dell'utente o del computer: non salvo niente. Se è "
                        "nell'etichetta, scegline un'altra con --macchina")


# ---------- che cosa si misura ----------

def hardware_pubblico(hw: dict) -> dict:
    def tondo(x):
        return None if x is None else round(x, 1)
    return {"sistema": hw.get("sistema"), "versione_sistema": hw.get("versione_sistema"),
            "architettura": hw.get("architettura"), "cpu": hw.get("cpu"), "thread": hw.get("thread"),
            "ram_gib": tondo(hw.get("ram_gib")), "memoria_unificata": bool(hw.get("memoria_unificata")),
            "gpu": [{"nome": g.get("nome"), "vram_gib": tondo(g.get("vram_gib"))} for g in hw.get("gpu") or []
                    if g.get("vram_gib") or hw.get("memoria_unificata")]}     # senza memoria: monitor virtuali


def versione_verice() -> str:
    try:
        return subprocess.run(["git", "describe", "--always", "--dirty"], cwd=RADICE_REPO, capture_output=True,
                              text=True, timeout=20, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def scegli_modelli(motore, hw: dict, kv: str, chiesti=None, info=motori.info_modello) -> tuple[list[dict], list[tuple]]:
    """(da provare, [(saltato, motivo)]), dal più piccolo. I modelli chiesti per nome si provano anche se sono
    Modelfile con «num_gpu» fissato, che senza chiederli si saltano: emulano un'altra macchina."""
    ignoti = [n for n in chiesti or [] if n not in motore.modelli]
    if ignoti:
        raise Fermo(f"modelli non installati in Ollama: {', '.join(ignoti)}")
    scelti, saltati = [], []
    for nome in sorted(chiesti or motore.modelli, key=lambda n: (motore.dimensioni.get(n) or 0, n)):
        dettagli = info(motore, nome)
        analisi = hardware.analizza_tag(nome, dettagli)
        voce = {"nome": nome, "dimensione": motore.dimensioni.get(nome), "info": dettagli,
                "esperti_in_ram": motori.esperti_in_ram(motore, nome, dettagli)}
        if analisi["non_generativo"]:
            saltati.append((nome, "non genera testo"))
        elif not chiesti and dettagli.get("verice.num_gpu") is not None:
            saltati.append((nome, "ha «num_gpu» fissato: emula un'altra macchina"))
        else:
            finestre = prova_avvio.finestre_da_provare(
                lambda f, v=voce: hardware.dove_gira(v, hw, f, kv) != "non_entra", analisi["contesto"])
            if finestre:
                scelti.append({"nome": nome, "finestre": finestre, "dove": hardware.dove_gira(voce, hw, finestre[0], kv)})
            else:
                saltati.append((nome, "per la stima non entra in memoria"))
    return scelti, saltati


# ---------- l'esecuzione ----------

class Registratore:
    """Sta fra le prove e il motore: tiene le risposte grezze e i flag, e si accorge di chi usa Ollama intanto."""

    def __init__(self, modello: str, controllo, ferma_se_disturbato: bool, chat, in_memoria, processi):
        self.modello, self.controllo, self.ferma = modello, controllo, ferma_se_disturbato
        self._chat, self._in_memoria, self._processi = chat, in_memoria, processi
        self.prova, self.finestra = "", None
        self.chiamate: list[dict] = []
        self.flag: dict[str, list[str] | None] = {}
        self.disturbi: list[str] = []

    def chat(self, motore, modello, messaggi, *, finestra=None, **altro):
        if self.controllo.annullato.is_set():
            raise RuntimeError("esecuzione fermata")
        try:
            testo, fine = self._chat(motore, modello, messaggi, finestra=finestra, **altro)
        except Exception:
            self.finestra = None            # dopo un errore il modello può non essere più in memoria
            raise
        fine = fine or {}
        self.chiamate.append({"prova": self.prova, "finestra": finestra, "testo": testo, **{
            k: fine.get(k) for k in ("tool_calls", "motivo", "token_letti", "token_generati", "lettura_tok_s", "tok_s",
                                     "caricamento_ms", "durata_ms") if fine.get(k) not in (None, [])}})
        if finestra == self.finestra and (fine.get("caricamento_ms") or 0) > RICARICA_MS:
            self._disturbo(f"{self.prova}: il modello si è ricaricato a metà ({fine['caricamento_ms'] / 1000:.0f} s)")
        self.finestra = finestra
        nome = calibrazione.normalizza(modello)
        altri = [v["nome"] for v in self._in_memoria(motore)["modelli"] if calibrazione.normalizza(v["nome"]) != nome]
        if altri:
            self._disturbo(f"{self.prova}: in Ollama c'era anche {', '.join(altri)}")
        if str(finestra) not in self.flag:
            self.flag[str(finestra)] = flag_per_finestra(finestra, self._processi())
        return testo, fine

    def _disturbo(self, testo: str) -> None:
        self.disturbi.append(testo)
        if self.ferma:
            self.controllo.annulla()


def attendi_libero(motore, *, in_memoria=motori.modelli_in_memoria, dormi=time.sleep, orologio=time.monotonic,
                   attesa: float = ATTESA_LIBERO_S) -> None:
    """Aspetta che Ollama non abbia modelli caricati, per due controlli di fila: fra un caricamento e l'altro un
    programma che ne alterna due lascia la memoria vuota per un momento."""
    fine, libero, detto = orologio() + attesa, 0, False
    while True:
        stato = in_memoria(motore)
        if not stato["raggiungibile"]:
            raise Fermo("Ollama non risponde: aprilo e rilancia lo stesso comando")
        caricati = [v["nome"] for v in stato["modelli"]]
        libero = 0 if caricati else libero + 1
        if libero >= 2:
            return
        if orologio() > fine:
            raise Fermo(f"Ollama è occupato da {', '.join(caricati) or 'un altro programma'}: chiudi il programma che lo usa, "
                        "o scarica il modello con «ollama stop <nome>», e rilancia lo stesso comando")
        if caricati and not detto:
            print(f"  aspetto: in Ollama c'è {', '.join(caricati)}", flush=True)
            detto = True
        dormi(PAUSA_S)


def una_esecuzione(motore, voce: dict, variante: int, *, ferma_se_disturbato: bool, chat=motori.chat_completa,
                   in_memoria=motori.modelli_in_memoria, processi=processi_motore, scarica=motori.scarica_modello) -> dict:
    """Prova di avvio e prove lunghe di un modello, su una variante. {"annullata": True, …} se è stata fermata
    da un disturbo: allora non contiene voti."""
    nome, controllo = voce["nome"], motori.Scaricamento()
    reg = Registratore(nome, controllo, ferma_se_disturbato, chat, in_memoria, processi)
    esito = {"variante": variante, "inizio": datetime.now().astimezone().isoformat(timespec="seconds"),
             "motore": f"Ollama {motore.versione}".strip(), "verice": versione_verice(),
             "impronta_pesi": (motore.digests.get(nome) or "")[:12]}
    annullata, partenza = False, time.monotonic()
    reg.prova = "avvio"
    for ev in prova_avvio.prova(motore, nome, voce["finestre"], controllo=controllo, chat=reg.chat, in_memoria=in_memoria):
        if ev["tipo"] == "errore":
            raise Fermo(ev["testo"])
        annullata = annullata or ev["tipo"] == "annullato"
        if ev["tipo"] == "risultato":
            esito["avvio"] = {k: v for k, v in ev["prova"].items() if k != "da_riprovare"}
    if not annullata and esito["avvio"]["esito"] != "non_parte":
        # Lo stesso limite che applica Verice: dove il modello è lento o non parte, la prova non si fa.
        limite = esito["avvio"].get("finestra_fluida") or esito["avvio"].get("finestra_max") or max(voce["finestre"])
        esito["lunghe"] = {}
        for ev in prove_lunghe.esegui(motore, nome, [f for f in voce["finestre"] if f <= limite], versione=motore.versione,
                                      controllo=controllo, chat=reg.chat, varianti=(variante,)):
            if ev["tipo"] == "errore":
                raise Fermo(ev["testo"])
            annullata = annullata or ev["tipo"] == "annullato"
            if ev["tipo"] == "progresso":
                reg.prova = ev["prova"]
            elif ev["tipo"] == "prova":
                esito["lunghe"][ev["prova"]] = {k: v for k, v in ev["esito"].items() if k not in ("esecuzioni", "motore")}
    scarica(motore, nome)
    if annullata:
        return {"annullata": True, "disturbi": reg.disturbi}
    return {**esito, "durata_s": round(time.monotonic() - partenza, 1), "disturbi": reg.disturbi, "flag": reg.flag,
            "chiamate": reg.chiamate}


def esegui_variante(motore, voce: dict, variante: int, *, attendi=attendi_libero, **sonde) -> dict:
    """Un'esecuzione, rifatta una volta se un altro programma l'ha disturbata. La seconda va comunque fino in
    fondo: i voti valgono, perché il testo arriva intero; i tempi no."""
    attendi(motore)
    esito = una_esecuzione(motore, voce, variante, ferma_se_disturbato=True, **sonde)
    if not esito.get("annullata"):
        return esito
    prima = esito["disturbi"]
    print(f"  disturbata ({prima[0]}): la rifaccio", flush=True)
    attendi(motore)
    return {**una_esecuzione(motore, voce, variante, ferma_se_disturbato=False, **sonde), "rifatta_per": prima}


# ---------- i numeri ----------

def valore(esecuzione: dict, chiave: str, tempo: bool) -> float | None:
    if tempo:
        return None if esecuzione["disturbi"] else (esecuzione.get("avvio") or {}).get(chiave)
    return ((esecuzione.get("lunghe") or {}).get(chiave) or {}).get("punteggio")


def riassunto(esecuzioni: list[dict]) -> dict[str, dict]:
    """{misura: {"mediana", "minimo", "massimo", "n"}}; mancano le misure senza nemmeno un valore."""
    fuori = {}
    for chiave, _titolo, tempo in MISURE:
        valori = [x for x in (valore(e, chiave, tempo) for e in esecuzioni) if x is not None]
        if valori:
            fuori[chiave] = {"mediana": round(statistics.median(valori), 1), "minimo": min(valori), "massimo": max(valori),
                             "n": len(valori)}
    return fuori


def differenze_nette(riassunti: dict[str, dict], chiave: str, richieste: int) -> list[tuple[str, str]]:
    """[(migliore, peggiore)]: solo le coppie in cui il voto più basso del primo supera il più alto del secondo,
    con tutte le esecuzioni. Le altre, con così poche prove, non si distinguono."""
    r = {n: v[chiave] for n, v in riassunti.items() if v.get(chiave, {}).get("n", 0) >= max(2, richieste)}
    return [(a, b) for a in r for b in r if r[a]["minimo"] > r[b]["massimo"]]


def _numero(x: float) -> str:
    return f"{x:.0f}" if x >= 200 or x == int(x) else f"{x:.1f}".replace(".", ",")


def _cella(v: dict | None, richieste: int) -> str:
    if not v:
        return "—"
    testo = _numero(v["mediana"])
    if v["minimo"] != v["massimo"]:
        testo += f" ({_numero(v['minimo'])}-{_numero(v['massimo'])})"
    return testo + ("" if v["n"] == richieste else f" [{v['n']} su {richieste}]")


def markdown(dati: dict) -> str:
    quante, hw = dati["esecuzioni_chieste"], dati["hardware"]
    riassunti = {n: riassunto(m["esecuzioni"]) for n, m in dati["modelli"].items()}
    tutte = [e for m in dati["modelli"].values() for e in m["esecuzioni"]]
    gpu = ", ".join(g["nome"] + (f" {g['vram_gib']:.0f} GiB" if g["vram_gib"] else "") for g in hw["gpu"]) or "nessuna"
    righe = [f"# Banco di riferimento: {dati['macchina']}, {dati['data']}", "",
             "Generato da `scripts/banco_riferimento.py`. Protocollo: [README.md](README.md). Dati grezzi: "
             f"[{dati['data']}_{dati['macchina']}.json]({dati['data']}_{dati['macchina']}.json).", "",
             f"- **Computer:** {hw['sistema']} {hw['versione_sistema']}, {hw['cpu']}, {hw['ram_gib']} GiB di RAM"
             f"{' unificata' if hw['memoria_unificata'] else ''}; GPU: {gpu}",
             f"- **Motore:** {', '.join(sorted({e['motore'] for e in tutte})) or '—'}",
             f"- **Verice:** {', '.join(sorted({e['verice'] or 'versione ignota' for e in tutte})) or '—'}, prove lunghe "
             f"versione {dati['versione_prove_lunghe']}",
             f"- **Esecuzioni per modello:** {quante}, ognuna su una variante diversa delle prove", ""]
    if not dati["completo"]:
        righe += ["**Misura non finita:** rilanciare lo stesso comando per completarla.", ""]
    righe += ["## Risultati", "", "Mediana, e fra parentesi minimo e massimo. Voti da 0 a 100.", "",
              "| Modello | Avvio | " + " | ".join(t for _, t, _ in MISURE) + " |", "|---" * (len(MISURE) + 2) + "|"]
    for nome, m in dati["modelli"].items():
        avvii = sorted({e["avvio"]["esito"].replace("_", " ") for e in m["esecuzioni"]})
        righe.append(f"| `{nome}` | {', '.join(avvii) or '—'} | "
                     + " | ".join(_cella(riassunti[nome].get(c), quante) for c, _, _ in MISURE) + " |")
    righe += ["", "## Quali differenze contano", "",
              "Un modello supera un altro solo se il suo voto peggiore è più alto del migliore dell'altro. Le coppie che "
              "non compaiono **non sono distinguibili** con queste prove.", ""]
    for chiave, titolo, _ in VOTI:
        coppie: dict[str, list[str]] = {}
        for a, b in differenze_nette(riassunti, chiave, quante):
            coppie.setdefault(a, []).append(f"`{b}`")
        testo = "; ".join(f"`{a}` supera {', '.join(b)}" for a, b in coppie.items())
        righe.append(f"- **{titolo}:** {testo or 'nessuna differenza netta'}.")
    righe += ["", "## Memoria e flag effettivi", "",
              "Letti da Ollama e dal processo che ha avviato, alla prima esecuzione. Senza percorsi né indirizzi.", ""]
    for nome, m in dati["modelli"].items():
        if not m["esecuzioni"]:
            continue
        prima = m["esecuzioni"][0]
        a = prima["avvio"]
        memoria = f"{a['memoria_gib']} GiB, di cui {a['vram_gib']} sulla GPU, a {a.get('finestra_effettiva')} token" \
            if a.get("memoria_gib") is not None and a.get("vram_gib") is not None else "memoria non dichiarata"
        righe.append(f"- `{nome}` (pesi `{prima['impronta_pesi'] or '?'}`): {memoria}")
        righe += [f"  - finestra {f}: " + (f"`{' '.join(v)}`" if v else "flag non leggibili")
                  for f, v in sorted(prima["flag"].items(), key=lambda x: int(x[0]))]
    note = [f"- `{n}`, variante {e['variante']}: {'; '.join(e['disturbi'])}. Tempi non validi." for n, m in
            dati["modelli"].items() for e in m["esecuzioni"] if e["disturbi"]]
    note += [f"- `{n}`, variante {e['variante']}: rifatta, la prima volta un altro programma usava Ollama." for n, m in
             dati["modelli"].items() for e in m["esecuzioni"] if e.get("rifatta_per") and not e["disturbi"]]
    note += [f"- `{n}`, variante {e['variante']}, {p}: senza voto, {x['motivo']}." for n, m in dati["modelli"].items()
             for e in m["esecuzioni"] for p, x in (e.get("lunghe") or {}).items() if x["punteggio"] is None]
    note += [f"- `{n}`: saltato, {perche}." for n, perche in dati["saltati"]]
    if note:
        righe += ["", "## Da sapere", "", *note]
    return "\n".join(righe) + "\n"


# ---------- file ----------

def salva(cartella: Path, dati: dict) -> Path:
    controlla_privato(dati)
    cartella.mkdir(parents=True, exist_ok=True)
    base = cartella / f"{dati['data']}_{dati['macchina']}"
    for percorso, testo in ((base.with_suffix(".json"), json.dumps(dati, ensure_ascii=False, indent=1) + "\n"),
                            (base.with_suffix(".md"), markdown(dati))):
        provvisorio = percorso.with_name(percorso.name + ".tmp")
        provvisorio.write_text(testo, encoding="utf-8", newline="\n")
        os.replace(provvisorio, percorso)
    return base.with_suffix(".md")


def apri(cartella: Path, macchina: str, oggi: str, hw: dict, esecuzioni: int) -> dict:
    """La misura da continuare (quella di oggi, o l'ultima non finita di questa macchina), oppure una nuova."""
    nuovi = {"formato": VERSIONE_FORMATO, "versione_prove_lunghe": calibrazione.VERSIONE_PROVE_LUNGHE, "macchina": macchina,
             "data": oggi, "hardware": hw, "esecuzioni_chieste": esecuzioni, "completo": False, "saltati": [], "modelli": {}}
    vecchi = sorted(p for p in cartella.glob(f"*_{macchina}.json") if re.fullmatch(r"\d{4}-\d\d-\d\d", p.name[:10])
                    and p.name[11:-5] == macchina)
    if not vecchi:
        return nuovi
    dati = json.loads(vecchi[-1].read_text(encoding="utf-8"))
    if dati["data"] != oggi and dati["completo"]:
        return nuovi
    chiavi = ("formato", "versione_prove_lunghe", "hardware", "esecuzioni_chieste")
    if any(dati.get(k) != nuovi[k] for k in chiavi):
        raise Fermo(f"{vecchi[-1].name} è stato fatto con altre prove, un altro computer o un altro numero di esecuzioni: "
                    "usa un'altra etichetta con --macchina")
    return dati


def misura(motore, voci: list[dict], saltati: list[tuple], dati: dict, cartella: Path, esegui=esegui_variante) -> Path:
    """Esegue quello che manca, salvando dopo ogni esecuzione."""
    dati["saltati"], dati["completo"] = [list(s) for s in saltati], False
    percorso = cartella
    for i, voce in enumerate(voci, start=1):
        nome, pesi = voce["nome"], (motore.digests.get(voce["nome"]) or "")[:12]
        m = dati["modelli"].setdefault(nome, {"esecuzioni": []})
        # Pesi riscaricati nel frattempo: le esecuzioni vecchie sono di un altro modello.
        m["esecuzioni"] = [e for e in m["esecuzioni"] if e["impronta_pesi"] == pesi]
        for variante in prove_lunghe.VARIANTI[:dati["esecuzioni_chieste"]]:
            if any(e["variante"] == variante for e in m["esecuzioni"]):
                continue
            print(f"{nome} ({i} di {len(voci)}), esecuzione {variante} di {dati['esecuzioni_chieste']}", flush=True)
            e = esegui(motore, voce, variante)
            m["esecuzioni"] = sorted([*m["esecuzioni"], e], key=lambda x: x["variante"])
            percorso = salva(cartella, dati)
            voti = ", ".join(f"{t} {_numero(v)}" for c, t, _ in VOTI if (v := valore(e, c, False)) is not None)
            print(f"  {e['avvio']['esito'].replace('_', ' ')}; {voti or 'nessun voto'}; {e['durata_s']:.0f} s", flush=True)
    dati["completo"] = True
    return salva(cartella, dati)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Banco di riferimento: prova di avvio e prove lunghe, 3 varianti per modello.")
    p.add_argument("--macchina", help="etichetta pubblica del computer, es. win-rtx5080-64gb (minuscole, cifre e trattini)")
    p.add_argument("--modelli", nargs="+", help="modelli da provare (default: tutti quelli che entrano in memoria)")
    p.add_argument("--esecuzioni", type=int, default=len(prove_lunghe.VARIANTI), choices=prove_lunghe.VARIANTI)
    p.add_argument("--uscita", type=Path, default=CARTELLA_USCITA)
    p.add_argument("--elenco", action="store_true", help="mostra che cosa farebbe, senza eseguire niente")
    a = p.parse_args(argv)
    for flusso in (sys.stdout, sys.stderr):             # la console di Windows può non essere in UTF-8
        if hasattr(flusso, "reconfigure"):
            flusso.reconfigure(errors="replace")
    if not a.elenco and not ETICHETTA.match(a.macchina or ""):
        p.error("serve --macchina con un'etichetta come win-rtx5080-64gb: minuscole, cifre e trattini")
    try:
        motore = next((m for m in motori.scopri() if m.tipo == "ollama"), None)
        if motore is None:
            raise Fermo("Ollama non risponde: aprilo e riprova")
        motore.keep_alive = "5m"                        # con 0 si ricaricherebbe a ogni chiamata
        hw = hardware.rileva()
        voci, saltati = scegli_modelli(motore, hw, hardware.kv_rilevata()["tipo"], a.modelli)
        print(f"Ollama {motore.versione}; {len(voci)} modelli, {a.esecuzioni} esecuzioni ciascuno:")
        for v in voci:
            print(f"  {v['nome']}: finestre {', '.join(map(str, v['finestre']))}; per la stima «{v['dove']}»")
        for nome, motivo in saltati:
            print(f"  saltato {nome}: {motivo}")
        if a.elenco:
            return 0
        if not voci:
            raise Fermo("nessun modello da provare")
        dati = apri(a.uscita, a.macchina, datetime.now().date().isoformat(), hardware_pubblico(hw), a.esecuzioni)
        print(f"\nFatto. Riassunto: {misura(motore, voci, saltati, dati, a.uscita)}")
        return 0
    except Fermo as e:
        print(f"Fermo: {e}.", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrotto: le esecuzioni finite sono salvate. Rilancia lo stesso comando per riprendere.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
