"""
Modo «codice»: più candidati Python, ciascuno con i propri test, scelti eseguendo i test.

Perché così: sul banco B (campagna del 3 dicembre 2026, gemma4 26B QAT, Docker v4)
il braccio più semplice, best-of-N scelto sui test, ha battuto sia il modello in
colpo unico sia F-TTC sul compito tenuto da parte b004 (medie 12,0 contro 7,7 su
3 esecuzioni ciascuno, contate dai file di risultato). In chat però non ci sono
test pubblici: li scrive il modello. Ogni candidato si esegue contro i test di
TUTTI i candidati e vince chi ne supera di più (idea di CodeT, Chen et al. 2022:
i test scritti dal modello valgono più come giuria che uno per uno).
⚠ Questa variante con i test del modello NON è ancora misurata sul banco B.

Modalità (Blocco 4): «Rapida», il default, scrive un candidato solo, lo verifica e lo ripara
se fallisce; «Approfondita» è il confronto fra 3 candidati descritto sopra.

Rilancio a un clic (15/12/2026): se la Rapida finisce la verifica con meno di metà dei test
superati (`SOGLIA_RILANCIO`), l'evento di risultato porta `dettagli["rilancio_consigliato"]` con la
richiesta originale e il motivo; la pagina lo trasforma in «Riprova in Approfondita». Serve solo a
rendere raggiungibile con un clic l'unica mossa utile in un vicolo cieco: vedi
`rilancio_consigliato`.

Prima dei candidati, un triage (una chiamata, temperatura 0, schema JSON) controlla
premesse, dati mancanti e limiti della sandbox. Si risponde con un chiarimento invece di
scrivere codice solo se ci sono premesse errate; dati mancanti e limiti diventano
assunzioni dichiarate e avvisi. Un guasto del triage lascia procedere.

Il codice del modello gira solo nel container della sandbox (`sandbox.py`: niente
rete, root in sola lettura, utente non root, limiti di memoria e processi). Se
Docker non c'è, il codice non viene eseguito e la risposta lo dichiara.
"""
import ast
import logging
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from ... import hardware
from ...motori import chat_completa, estrai_json, finestra_a_gradini, stima_token

_log = logging.getLogger(__name__)


PROMPT_SISTEMA = """Sei un ingegnere software esperto. Scrivi codice Python 3.12 corretto, semplice e leggibile.
Rispondi con ESATTAMENTE due blocchi di codice e una breve spiegazione finale (massimo 5 righe):

```python file=soluzione.py
# il modulo con la soluzione completa
```

```python file=test_soluzione.py
import unittest
from soluzione import *
# almeno 6 test unittest: casi normali, casi limite, errori attesi dalla richiesta
```

Regole: solo libreria standard; niente input() bloccanti; i test devono finire in pochi secondi.
Lo script e i suoi test sono due cose diverse. I vincoli della sandbox (nessun file del computer
dell'utente, nessuna rete) riguardano solo l'esecuzione dei test automatici: lo script scritto per
l'utente può accettare percorsi di file (argparse, pathlib.Path) e leggere file reali sul suo computer,
se la richiesta lo chiede. Nei test crea tu i file che servono in una cartella temporanea
(tempfile.TemporaryDirectory con pathlib): file di testo o piccoli binari sintetici costruiti con
bytes, struct, hashlib, re, dis o altri moduli della libreria standard; i test non leggono altri file e
non usano la rete.
Mai funzioni simulate o segnaposto: niente `return f"Analisi simulata per: {path}"`, `pass`, `...`,
TODO, `raise NotImplementedError` o funzioni che ignorano l'input. Se una parte non si può fare con la
libreria standard, implementa per davvero quello che si può e dichiara il resto nella spiegazione.
Non inventare dati che non
conosci con certezza (aliquote, normative, prezzi, regole di business): mettili in costanti
con un nome esplicito in cima al modulo, con un commento «DA CONFERMARE», e dichiarali nella
spiegazione. Per un dettaglio secondario non specificato scegli il valore più semplice e
dichiaralo nella spiegazione."""

# ---------- triage: prima di scrivere codice, la richiesta ha senso ed è completa? ----------
#
# Perché: chiedendo «calcola il 730 dalla RAL con IRPEF e aggiungi una GUI» il modello
# obbediva alla cieca (uso reale, 7/12): il 730 non si ricava dalla sola RAL, le aliquote le
# avrebbe inventate, e una GUI non si verifica in una sandbox senza schermo. Il triage è una
# chiamata sola, a temperatura 0, con lo schema JSON imposto.
# ⚠ Il giudice è lo stesso modello locale: quante richieste valide blocca per errore NON è
# misurato. Per questo il codice blocca solo per premesse errate, mai due volte di seguito
# (vedi triage e _forza_procedi), e un guasto lascia passare la richiesta (fail-open).

STATO_TRIAGE = "Controllo che la richiesta sia chiara e completa…"
MARCATORE_CHIARIMENTO = "**Prima di scrivere il codice serve un chiarimento.**"
MAX_TOKEN_TRIAGE = 1024
MAX_VOCI_TRIAGE = 8

PROMPT_TRIAGE = """Sei un analista che controlla una richiesta di codice Python PRIMA che venga scritto.
Il codice verrà scritto da un modello locale senza accesso a internet e verificato eseguendo test in
una sandbox Docker isolata: senza rete, senza schermo, senza i file del computer dell'utente, solo
libreria standard. Questi vincoli riguardano solo l'esecuzione dei test automatici, NON quello che lo
script farà sul computer dell'utente: lo script può accettare un percorso di file (argparse, pathlib) e
leggere file reali, e i test lo proveranno con file temporanei creati apposta.
Non rifiutare uno script solo perché prende un percorso su disco o legge file, e
non chiedere di incollare il contenuto del file nel prompt. Puoi invece chiedere chiarimenti legittimi
sul formato del file o sull'obiettivo dell'analisi, se cambiano davvero il programma.

Rispondi SOLO con un oggetto JSON con questi campi:
- "procedi" (booleano): false solo se scrivere il codice adesso produrrebbe un risultato sbagliato o
  fuorviante, cioè se c'è almeno uno di questi casi:
  * una premessa di dominio sbagliata (es. confondere due calcoli diversi, chiedere un risultato che
    non si ricava dai dati indicati);
  * dati critici mancanti che andrebbero inventati: norme, aliquote o tariffe aggiornate, parametri
    di business, formati di file non descritti;
  * un'ambiguità grave, con interpretazioni che portano a programmi molto diversi.
  true se la richiesta è chiara e autocontenuta, se i dettagli mancanti sono secondari, oppure se nella
  conversazione l'utente ha già chiarito o ha chiesto di procedere con assunzioni dichiarate.
  Sono SECONDARI, e non vanno né in "dati_mancanti" né usati per bloccare: aspetto e layout
  dell'interfaccia, stile, nomi, messaggi, scelta della libreria, funzioni in più che l'utente non ha
  chiesto, casi limite e gestione degli errori (input non validi, divisione per zero, decimali): li
  decide chi scrive il codice. Non chiedere estensioni di una richiesta che dice già che cosa fare.
- "premesse_errate": lista di frasi, gli errori di dominio o i presupposti scorretti (vuota se nessuno).
- "dati_mancanti": lista di frasi, i dati o le regole che l'utente dovrebbe fornire o confermare.
- "limiti_sandbox": lista di frasi, le parti della richiesta che nella sandbox non si possono eseguire o
  verificare (interfacce grafiche come Tkinter, rete, servizi esterni, input interattivo). Leggere file
  da un percorso NON è un limite: i test usano file temporanei. Un limite della sandbox da solo NON è
  un motivo per procedi=false.
- "risposta_utente": se procedi è false, una risposta breve in italiano per l'utente che corregge le
  premesse, dice che cosa manca e propone come proseguire; altrimenti stringa vuota.
Non scrivere codice."""

_VOCI_TRIAGE = ("premesse_errate", "dati_mancanti", "limiti_sandbox")
SCHEMA_TRIAGE = {
    "type": "object",
    "properties": {"procedi": {"type": "boolean"},
                   **{k: {"type": "array", "items": {"type": "string"}} for k in _VOCI_TRIAGE},
                   "risposta_utente": {"type": "string"}},
    "required": ["procedi", *_VOCI_TRIAGE, "risposta_utente"],
    "additionalProperties": False,
}
# L'utente che dice di andare avanti non deve ricevere un'altra domanda.
_PROCEDI_ESPLICITO = re.compile(r"\b(procedi|prosegui|vai avanti|vai pure|continua comunque)\b", re.I)

_FILE_IN_INTESTAZIONE = re.compile(r"file\s*[=:]\s*[\"']?([\w./-]+\.py)", re.I)
_NOME_IN_TESTA = re.compile(r"^\s*#\s*(?:file\s*[=:]\s*)?([\w./-]+\.py)\s*$")
# Misurato il 4/12 con gemma4 12B: l'etichetta del file finisce DENTRO il blocco, come prima
# riga di codice («python file=soluzione.py»): lasciata lì è un SyntaxError e nessun test
# si carica. È anche la spiegazione più probabile dei 2 candidati su 3 scartati con il 26B.
_ETICHETTA_IN_TESTA = re.compile(r"^\s*(?:python|py)?\s*file\s*[=:]\s*[\"']?([\w./-]+\.py)[\"']?\s*$", re.I)


@dataclass
class Candidato:
    indice: int
    codice: str | None = None
    test: str | None = None
    spiegazione: str = ""
    errore: str | None = None
    esiti: dict = field(default_factory=dict)   # nome test -> "passato"/"fallito"/...
    errori_import: dict = field(default_factory=dict)   # modulo di test -> dettaglio
    riparato: bool = False

    @property
    def valido(self):
        return bool(self.codice and self.test)


def blocchi_recintati(testo: str) -> tuple[list[tuple[str, str]], str]:
    """([(intestazione, corpo)], prosa fuori dai blocchi), leggendo le righe in ordine.

    Un blocco si apre con una riga che inizia con ``` e si chiude con una riga fatta
    solo di ```: così un ``` dentro una stringa del codice non chiude nulla, e la prosa
    fra due blocchi non viene mai presa per codice. Un blocco non chiuso arriva a fine testo.
    """
    blocchi, prosa, aperto, intest, corpo = [], [], False, "", []
    for riga in (testo or "").splitlines():
        if not aperto and riga.lstrip().startswith("```"):
            aperto, intest, corpo = True, riga.lstrip()[3:].strip(), []
        elif aperto and riga.strip() == "```":
            blocchi.append((intest, "\n".join(corpo) + "\n"))
            aperto = False
        elif aperto:
            corpo.append(riga)
        else:
            prosa.append(riga)
    if aperto:
        blocchi.append((intest, "\n".join(corpo) + "\n"))
    return blocchi, "\n".join(prosa).strip()


def _nome_file(intest: str, corpo: str) -> tuple[str, str]:
    """(nome del file o "", corpo senza l'eventuale riga d'etichetta)."""
    m = _FILE_IN_INTESTAZIONE.search(intest)
    if m:
        return Path(m.group(1)).name, corpo
    righe = corpo.split("\n")
    prima = righe[0] if righe else ""
    m = _ETICHETTA_IN_TESTA.match(prima)
    if m:
        return Path(m.group(1)).name, "\n".join(righe[1:])     # la riga d'etichetta non è codice
    m = _NOME_IN_TESTA.match(prima)
    return (Path(m.group(1)).name, corpo) if m else ("", corpo)


def estrai_blocchi(testo: str) -> tuple[str | None, str | None, str]:
    """(soluzione, test, spiegazione) dalla risposta del modello.

    Il nome del file si cerca nell'intestazione del blocco (```python file=soluzione.py),
    poi nella prima riga del corpo. Se mancano entrambi e i blocchi di codice sono
    esattamente due, quello con unittest sono i test e l'altro la soluzione.
    """
    blocchi, prosa = blocchi_recintati(testo)
    codice = test = None
    anonimi = []
    for intest, corpo in blocchi:
        if intest and not re.match(r"^(python|py)\b", intest, re.I) and "file" not in intest.lower():
            continue                                  # blocchi di altri linguaggi (bash, testo…)
        nome, corpo = _nome_file(intest, corpo)
        if not corpo.strip():
            continue
        if nome == "soluzione.py":
            codice = codice or corpo
        elif nome == "test_soluzione.py":
            test = test or corpo
        else:
            anonimi.append(corpo)
    if not (codice and test) and len(anonimi) == 2:
        t = [b for b in anonimi if "unittest" in b]
        s = [b for b in anonimi if "unittest" not in b]
        if len(t) == 1 and len(s) == 1:
            codice, test = codice or s[0], test or t[0]
    return codice, test, prosa


# ---------- Docker su macOS e Linux ----------
# Il comando docker lo trova lo scheletro (hardware.trova_docker: PATH e percorsi standard di
# macOS e Linux). Qui si chiama con il percorso assoluto; la sandbox (sandbox.py) lo chiama per
# nome, e per lei lo scheletro mette la cartella nel PATH una volta all'avvio (server.crea_app).


def piattaforma_da_architettura(architettura: str) -> str | None:
    """La piattaforma Docker nativa dall'architettura del demone (`docker info`): «aarch64» su
    Apple Silicon (Docker Desktop, OrbStack, Colima) e su Linux ARM, «x86_64» sui PC."""
    a = (architettura or "").strip().lower()
    return {"aarch64": "linux/arm64", "arm64": "linux/arm64", "x86_64": "linux/amd64", "amd64": "linux/amd64"}.get(a)


# Piattaforma letta dal demone all'ultimo controllo: vale più di platform.machine(), che con un
# Python x86_64 sotto Rosetta direbbe «x86_64» su un Mac Apple Silicon e farebbe emulare amd64.
_PIATTAFORMA_DEMONE: str | None = None


def stato_sandbox() -> tuple[bool, str]:
    """(pronta, motivo). Pronta = demone Docker attivo E immagine della sandbox già sul disco.

    L'immagine si controlla in anticipo: la sandbox gira con --pull never, quindi
    senza immagine fallirebbe solo dopo minuti di generazione dei candidati.
    """
    global _PIATTAFORMA_DEMONE
    docker = hardware.trova_docker()
    if not docker:
        return False, "Docker non è installato"
    try:
        p = subprocess.run([docker, "info", "--format", "{{.ServerVersion}} {{.Architecture}}"],
                           capture_output=True, text=True, timeout=8)
        if p.returncode != 0 or not p.stdout.strip():
            return False, "Docker non è avviato"
        parti = p.stdout.split()
        _PIATTAFORMA_DEMONE = piattaforma_da_architettura(parti[1]) if len(parti) > 1 else None
        from .sandbox import IMMAGINE
        p = subprocess.run([docker, "image", "inspect", IMMAGINE], capture_output=True, text=True, timeout=8)
        if p.returncode != 0:
            return False, f"manca l'immagine della sandbox: scaricala una volta con «docker pull {IMMAGINE}»"
    except (OSError, subprocess.TimeoutExpired):
        return False, "Docker non risponde"
    return True, ""


def docker_disponibile() -> bool:
    return stato_sandbox()[0]


def _esegui_docker(file: dict, moduli: list[str], timeout: int = 60) -> dict:
    from . import sandbox
    # La sandbox sceglie la piattaforma da platform.machine() (mai amd64 forzato su arm64); se
    # il demone ha dichiarato la sua architettura, vale quella (caso Rosetta). Nessun volume:
    # i file entrano da stdin in un tmpfs, quindi /private/tmp di macOS non c'entra.
    return sandbox.esegui_test(file, moduli, timeout=timeout, piattaforma=_PIATTAFORMA_DEMONE)


def valuta_incrociata(candidati: list[Candidato], esegui=_esegui_docker) -> None:
    """Esegue il codice di ogni candidato contro i test di tutti i candidati validi.

    I test del candidato j stanno nel modulo `test_c{j}`; l'esito per test si
    registra in `cand.esiti` con chiavi come `test_c2.Classe.test_x`.
    """
    validi = [c for c in candidati if c.valido]
    file_test = {f"test_c{c.indice}.py": c.test for c in validi}
    moduli = [f"test_c{c.indice}" for c in validi]
    for c in validi:
        esito = esegui({"soluzione.py": c.codice, **file_test}, moduli)
        c.esiti = {nome: t.get("esito") for nome, t in (esito.get("test") or {}).items()}
        c.errori_import = {nome: str(t.get("dettaglio", ""))[-400:]
                           for nome, t in (esito.get("test") or {}).items() if "." not in nome}
        if esito.get("stato") != "completato" and not c.esiti:
            c.errore = f"esecuzione: {esito.get('stato')} — {str(esito.get('dettaglio', ''))[-300:]}"


def test_discriminanti(candidati: list[Candidato]) -> set[str]:
    """Test che separano i candidati: non superati da tutti né falliti da tutti.

    Un test fallito da tutti i candidati è più probabilmente sbagliato lui che
    tutti i candidati; uno superato da tutti non aiuta a scegliere.
    """
    validi = [c for c in candidati if c.esiti]
    nomi = set().union(*(c.esiti.keys() for c in validi)) if validi else set()
    out = set()
    for n in nomi:
        valori = {c.esiti.get(n) == "passato" for c in validi}
        if len(valori) > 1:
            out.add(n)
    return out


# ---------- implementazioni finte: controllo deterministico sul codice ----------
#
# Perché: con un modello da 4B (prova dal vivo, «reverse engineering di un programma dato il path») un
# candidato ha scritto `return f"Analisi simulata per: {file_path}"` con 6 test che verificano proprio
# quella stringa, e ha vinto il confronto fra 3 candidati perché superava più test (8/13). I test scritti
# dal modello non bastano a smascherarlo: lo fa l'albero sintattico, senza eseguire nulla.
# ⚠ Regole euristiche: quante implementazioni vere scambiano per finte NON è misurato. Per questo una
# funzione banale isolata in un modulo con logica vera non basta: serve almeno metà delle funzioni.

_INDIZI_SIMULAZIONE = re.compile(r"simul(?!tane)|placeholder|segnaposto|mock|dummy|(?<![a-z])fint[oaie]", re.I)
# Chiamate che non elaborano nulla: una funzione che fa solo queste resta «banale».
_CHIAMATE_BANALI = frozenset({"print", "str", "repr", "format", "dict", "list", "tuple", "set"})
# Segnaposto voluti (metodi astratti, firme di overload) e accessori che possono restituire una costante.
_DECORATORI_ESCLUSI = frozenset({"abstractmethod", "overload", "property", "setter", "getter", "deleter"})


def _nome_decoratore(d: ast.expr) -> str:
    d = d.func if isinstance(d, ast.Call) else d
    return d.attr if isinstance(d, ast.Attribute) else d.id if isinstance(d, ast.Name) else ""


def _funzioni_da_valutare(albero: ast.AST) -> list:
    return [f for f in ast.walk(albero) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
            and not (f.name.startswith("__") and f.name.endswith("__"))
            and not {_nome_decoratore(d) for d in f.decorator_list} & _DECORATORI_ESCLUSI]


def _corpo(f) -> list:
    """Il corpo senza la docstring iniziale."""
    corpo = f.body
    if corpo and isinstance(corpo[0], ast.Expr) and isinstance(corpo[0].value, ast.Constant) \
            and isinstance(corpo[0].value.value, str):
        corpo = corpo[1:]
    return corpo


def _non_implementata(nodo) -> bool:
    if not isinstance(nodo, ast.Raise) or nodo.exc is None:
        return False
    e = nodo.exc.func if isinstance(nodo.exc, ast.Call) else nodo.exc
    return isinstance(e, ast.Name) and e.id == "NotImplementedError"


def _segnaposto(corpo: list) -> bool:
    """Solo `pass`, `...` o `raise NotImplementedError` (o nulla oltre la docstring)."""
    return all(isinstance(s, ast.Pass) or _non_implementata(s)
               or isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis
               for s in corpo)


def _chiamate_vere(nodi) -> bool:
    for n in nodi:
        for x in ast.walk(n):
            if isinstance(x, ast.Call) and not (isinstance(x.func, ast.Name) and x.func.id in _CHIAMATE_BANALI):
                return True
    return False


def _parametri(f) -> list[str]:
    a = f.args
    nomi = [x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)] + [x.arg for x in (a.vararg, a.kwarg) if x]
    return [n for n in nomi if n not in ("self", "cls")]


def _testo_fisso(f, corpo: list) -> bool:
    """Riceve un input ma fa solo `return` di una stringa o di una f-string che non chiama niente (la
    risposta preconfezionata). Una costante senza parametri, es. `versione()`, è legittima."""
    return bool(_parametri(f)) and len(corpo) == 1 and isinstance(corpo[0], ast.Return) and (
        isinstance(corpo[0].value, ast.Constant) and isinstance(corpo[0].value.value, str)
        or isinstance(corpo[0].value, ast.JoinedStr) and not _chiamate_vere([corpo[0].value]))


def _banale(corpo: list) -> bool:
    """Al più 2 istruzioni, senza cicli, condizioni né chiamate che elaborano."""
    controllo = (ast.For, ast.AsyncFor, ast.While, ast.If, ast.With, ast.Try, ast.comprehension, ast.IfExp)
    return len(corpo) <= 2 and not _chiamate_vere(corpo) and \
        not any(isinstance(x, controllo) for s in corpo for x in ast.walk(s))


def _indizi(f, sorgente: str) -> bool:
    """Un indizio di simulazione nel nome, nella docstring, nelle stringhe o nei commenti della funzione."""
    testo = f.name + " " + (ast.get_source_segment(sorgente, f) or "")
    return bool(_INDIZI_SIMULAZIONE.search(testo))


def _albero(codice: str | None):
    try:
        return ast.parse(codice or "")
    except (SyntaxError, ValueError):
        return None


def funzioni_stub(codice: str | None) -> list[str]:
    """Le funzioni chiaramente finte, con il motivo: «nome (motivo)». Vuota se il codice non si compila
    (lo dicono già i test) o se non ce ne sono."""
    albero = _albero(codice)
    if albero is None:
        return []
    out = []
    for f in _funzioni_da_valutare(albero):
        corpo = _corpo(f)
        if _segnaposto(corpo):
            out.append(f"{f.name} (segnaposto: pass, ... o NotImplementedError)")
        elif _testo_fisso(f, corpo):
            out.append(f"{f.name} (restituisce un testo fisso)")
        elif _banale(corpo) and _indizi(f, codice):
            out.append(f"{f.name} (simulazione)")
    return out


def e_stub(codice: str | None) -> bool:
    """Vero se almeno metà delle funzioni del candidato sono finte: un'implementazione simulata, non
    un modulo vero con un dettaglio banale. Un modulo senza funzioni non si giudica qui."""
    albero = _albero(codice)
    if albero is None:
        return False
    funzioni = _funzioni_da_valutare(albero)
    finte = funzioni_stub(codice)
    return bool(funzioni) and bool(finte) and 2 * len(finte) >= len(funzioni)


def punteggio(c: Candidato) -> int:
    return sum(1 for e in c.esiti.values() if e == "passato")


def merito(c: Candidato) -> tuple[bool, int]:
    """Prima l'implementazione vera, poi i test superati: una simulazione con test facili non vince mai
    contro codice vero, qualunque sia il conto dei test."""
    return not e_stub(c.codice), punteggio(c)


def scegli(candidati: list[Candidato]) -> Candidato | None:
    """Il candidato vero che supera più test; a parità il primo (generato a temperatura bassa). Una
    simulazione resta scelta solo se lo sono tutti, e allora il verdetto lo dice."""
    validi = [c for c in candidati if c.valido]
    if not validi:
        return None
    return max(validi, key=lambda c: (*merito(c), -c.indice))


def _suo(c: Candidato, nome: str) -> bool:
    # Un errore d'import del modulo di test è registrato col solo nome del modulo, senza punto.
    return nome == f"test_c{c.indice}" or nome.startswith(f"test_c{c.indice}.")


def falliti_propri(c: Candidato) -> list[str]:
    return [n for n, e in c.esiti.items() if _suo(c, n) and e != "passato"]


def da_riparare(c: Candidato) -> bool:
    return bool(falliti_propri(c)) or not c.esiti or bool(c.errore) or e_stub(c.codice)


def leggi_json(testo: str) -> dict | None:
    """Il primo oggetto JSON nel testo, anche dentro ```json … ```, con prosa attorno o dopo un
    `<think>…</think>`; None se non c'è (motori.estrai_json, condiviso con gli altri vestiti)."""
    return estrai_json(testo)


def valida_triage(dati) -> dict | None:
    """Il triage normalizzato, o None se non è usabile (e allora si procede: fail-open).

    Un blocco senza nessun motivo non serve all'utente: vale come triage non valido."""
    if not isinstance(dati, dict) or not isinstance(dati.get("procedi"), bool):
        return None
    out = {"procedi": dati["procedi"]}
    for k in _VOCI_TRIAGE:
        voci = dati.get(k) or []
        if not isinstance(voci, list):
            return None
        out[k] = [re.sub(r"\s+", " ", v).strip()[:400] for v in voci if isinstance(v, str) and v.strip()][:MAX_VOCI_TRIAGE]
    risposta = dati.get("risposta_utente") or ""
    out["risposta_utente"] = risposta.strip()[:3000] if isinstance(risposta, str) else ""
    if not out["procedi"] and not (out["premesse_errate"] or out["dati_mancanti"] or out["risposta_utente"]):
        return None
    return out


def _forza_procedi(richiesta: str, storia: list[dict]) -> str | None:
    """Perché procedere anche se il triage direbbe di fermarsi, o None. Regole fisse, non del
    modello: al massimo un giro di domande, e «procedi» dell'utente vale sempre."""
    if _PROCEDI_ESPLICITO.search(richiesta or ""):
        return "l'utente ha chiesto di procedere"
    ultimo = next((m for m in reversed(storia) if m.get("role") == "assistant"), None)
    if ultimo and (ultimo.get("content") or "").lstrip().startswith(MARCATORE_CHIARIMENTO):
        return "chiarimento già chiesto al turno precedente"
    return None


def triage(motore, modello: str, richiesta: str, storia: list[dict] | None = None, *,
           finestra: int | None = None, traccia=None, progetto: str = "") -> dict:
    """Esito del triage, sempre utilizzabile. Campi in più: "valido" (False = guasto, si
    procede) e, se le regole fisse hanno sbloccato, "forzato" con il motivo. `progetto`: il
    blocco del progetto (vestiti.Contesto.progetto), così il triage non chiede ciò che dice già."""
    storia = storia or []
    messaggi = [{"role": "system", "content": PROMPT_TRIAGE + (progetto or "")}, *storia[-6:],
                {"role": "user", "content": "Richiesta da controllare:\n" + richiesta}]
    esito = None
    try:
        testo, _ = chat_completa(motore, modello, messaggi, temperatura=0.0, max_token=MAX_TOKEN_TRIAGE,
                                 schema=SCHEMA_TRIAGE, finestra=finestra, **_kw_traccia(traccia))
        esito = valida_triage(leggi_json(testo))
    except Exception:  # noqa: BLE001 — il triage non deve mai impedire di scrivere il codice
        esito = None
    if esito is None:
        return {"procedi": True, "valido": False, **{k: [] for k in _VOCI_TRIAGE}, "risposta_utente": ""}
    esito["valido"] = True
    if not esito["procedi"]:
        # Si blocca solo per premesse errate (decisione dell'autore, 7/12): dati mancanti e
        # dettagli diventano assunzioni dichiarate. Prova dal vivo del 7/12: il 26B fermava una
        # calcolatrice Tkinter chiara per chiedere il layout, anche con il prompt che lo vietava.
        motivo = _forza_procedi(richiesta, storia) or (
            None if esito["premesse_errate"] else "nessuna premessa errata: i dati mancanti diventano assunzioni dichiarate")
        if motivo:
            esito["procedi"], esito["forzato"] = True, motivo
    return esito


_triage = triage      # risolvi() ha un parametro «triage» che copre il nome della funzione


# ---------- modalità: Rapida (default) o Approfondita ----------
#
# Perché (Blocco 4, 8/12): tre candidati costano tre generazioni complete prima che l'utente
# veda qualcosa; per uno script normale bastano un candidato, la sua verifica e, se fallisce,
# la riparazione mirata. Il confronto fra tre candidati resta per i problemi difficili.
# ⚠ Quanto la Rapida perda in qualità rispetto all'Approfondita NON è misurato: sul banco B è
# misurato solo il best-of-N con i test pubblici del compito (vedi il docstring del modulo).
# Il tempo è circa proporzionale alle generazioni: 1 (+1 se si ripara) contro 3 (+1).

MODALITA = {"rapida": {"nome": "Rapida", "candidati": 1},
            "approfondita": {"nome": "Approfondita", "candidati": 3}}
MODALITA_PREDEFINITA = "rapida"


def modalita_valida(valore) -> str:
    """La modalità richiesta se esiste, altrimenti la predefinita (Rapida): mai un errore."""
    return valore if isinstance(valore, str) and valore in MODALITA else MODALITA_PREDEFINITA


def etichetta_modalita(modalita: str, n: int) -> str:
    """«Rapida», «Approfondita · 3 candidati»: quello che l'utente legge negli stati e nell'esito."""
    nome = MODALITA[modalita]["nome"]
    if modalita == "rapida" and n == 1:
        return nome
    return f"{nome} · {n} {'candidato' if n == 1 else 'candidati'}"


# ---------- Rapida in vicolo cieco: il rilancio a un clic verso l'Approfondita ----------
# Perché: la Rapida scrive un candidato solo e lo ripara una volta. Quando anche il riparato non
# passa i suoi test, la risposta dice «supera 0/1 test» e lascia l'utente fermo: l'unica mossa utile
# (rifare in Approfondita, dove i candidati sono tre e si confrontano) è a tre clic di distanza, in
# un menù che in Modalità standard non si guarda. Qui la risposta porta con sé l'informazione che
# serve alla pagina per offrirla con un clic solo.
# ⚠ Che l'Approfondita risolva davvero questi casi NON è misurato: è un secondo tentativo con più
# candidati, non una garanzia. Per questo il testo lo propone, non lo promette.
SOGLIA_RILANCIO = 0.5               # tasso di test superati sotto cui la Rapida propone il rilancio
MAX_RICHIESTA_RILANCIO = 4000       # la richiesta viaggia nei dettagli del messaggio: non senza tetto
CONSIGLIO_RILANCIO = ("In Approfondita Verice scrive tre soluzioni, le mette alla prova con i test di "
                      "tutte e tiene quella che ne supera di più.")


def rilancio_consigliato(c: Candidato, modalita: str, n: int, richiesta: str) -> dict | None:
    """Il rilancio da proporre dopo una Rapida finita male, o None se non serve proporre nulla.

    Si propone solo dalla Rapida a un candidato, solo dopo una verifica vera (quindi mai su un
    chiarimento di triage né senza l'ambiente isolato) e solo se la soluzione scelta supera meno di
    `SOGLIA_RILANCIO` dei test: con metà dei test superati o più c'è già qualcosa su cui lavorare,
    e un pulsante che invita a rifare tutto sarebbe rumore."""
    if modalita != "rapida" or n != 1 or c is None or not c.valido:
        return None
    totale, superati = len(c.esiti), punteggio(c)
    if totale and superati / totale >= SOGLIA_RILANCIO:
        return None
    if not totale:
        motivo = "I test non sono stati eseguiti, quindi la soluzione non è stata verificata."
    elif not superati:
        motivo = (f"La soluzione non supera nessuno dei suoi test ({superati} su {totale}), nemmeno dopo "
                  "la correzione automatica." if c.riparato else
                  f"La soluzione non supera nessuno dei suoi test ({superati} su {totale}).")
    else:
        motivo = f"La soluzione supera solo {superati} test su {totale}."
    return {"modalita": "approfondita", "richiesta": (richiesta or "")[:MAX_RICHIESTA_RILANCIO],
            "superati": superati, "totale": totale, "motivo": motivo, "consiglio": CONSIGLIO_RILANCIO}


def formatta_chiarimento(t: dict) -> str:
    righe = [MARCATORE_CHIARIMENTO, ""]
    if t["risposta_utente"]:
        righe += [t["risposta_utente"], ""]
    for chiave, titolo in (("premesse_errate", "Premesse da correggere"),
                           ("dati_mancanti", "Dati da fornire o confermare"),
                           ("limiti_sandbox", "Non verificabile nella sandbox (senza schermo né rete)")):
        if t[chiave]:
            righe += [f"**{titolo}:**", *(f"- {v}" for v in t[chiave]), ""]
    righe.append("Rispondi con i dati mancanti, oppure scrivi «procedi» e il codice userà assunzioni "
                 "dichiarate, in costanti da confermare.")
    return "\n".join(righe)


def _nota_generazione(t: dict | None) -> str:
    """Quello che il triage ha trovato e che il modello deve rispettare scrivendo il codice."""
    if not t:
        return ""
    parti = []
    if t.get("limiti_sandbox"):
        parti.append(
            "Limiti della sandbox in cui gireranno i test (senza schermo, senza rete): "
            + _elenco(t["limiti_sandbox"]) + "\nSepara la logica pura, in funzioni importabili e coperte dai "
            "test, dallo strato non verificabile: interfaccia grafica, rete, input interattivo. Importa tkinter "
            "(o altre librerie grafiche) SOLO dentro la funzione che costruisce l'interfaccia, chiamata da "
            "`if __name__ == \"__main__\":`; importare soluzione.py non deve aprire finestre né connessioni. "
            "test_soluzione.py verifica solo la logica.")
    da_dichiarare = t.get("dati_mancanti", []) + t.get("premesse_errate", [])
    if da_dichiarare:
        parti.append("Punti non chiariti dall'utente: " + _elenco(da_dichiarare) + "\nNon inventarli: "
                     "usa costanti con nome esplicito marcate «DA CONFERMARE» e dichiarale nella spiegazione.")
    return "\n\n".join(parti)


# Storia: gli ultimi turni, senza i test dei turni vecchi (il blocco <details> di _formatta: migliaia di
# caratteri che al modello non servono più) e, se non ci stanno, senza i turni più vecchi.
TURNI_STORIA = 6
TETTO_TOKEN_CODICE = 30000          # stima_token(prompt) + max_token oltre questo → si pota
RISERVA_NOTA = 600                  # token per la nota del triage, che arriva dopo
_DETTAGLI = re.compile(r"\n*<details>.*?</details>\s*", re.S)


def storia_compatta(storia: list[dict], richiesta: str, max_token: int, extra: list[dict] | None = None,
                    tetto: int = TETTO_TOKEN_CODICE) -> tuple[list[dict], int]:
    """(storia da mandare, turni tralasciati per stare sotto `tetto`). Ultimi TURNI_STORIA messaggi,
    senza i blocchi <details> delle risposte; poi via i più vecchi finché istruzioni + storia +
    richiesta + `extra` (la riparazione) + RISERVA_NOTA + `max_token` stanno sotto `tetto`. La
    storia tenuta comincia da un messaggio dell'utente."""
    ultimi = [({**m, "content": _DETTAGLI.sub("\n", m.get("content") or "").rstrip()}
               if m.get("role") == "assistant" else m) for m in storia[-TURNI_STORIA:]]
    fissi = [{"role": "system", "content": PROMPT_SISTEMA}, {"role": "user", "content": richiesta}, *(extra or [])]
    tenuti = list(ultimi)
    serve = stima_token(fissi + tenuti) + RISERVA_NOTA + max_token
    while tenuti and serve > tetto:
        serve -= stima_token([tenuti.pop(0)])
    if len(tenuti) < len(ultimi):
        while tenuti and tenuti[0].get("role") != "user":
            tenuti.pop(0)
    return tenuti, len(ultimi) - len(tenuti)


def avviso_storia(omessi: int) -> str:
    quanti = "il messaggio più vecchio" if omessi == 1 else f"i {omessi} messaggi più vecchi"
    return (f"Conversazione lunga: per stare nella memoria di lavoro del modello ho tralasciato {quanti} "
            "della conversazione. Se servono, ripeti nella richiesta i dettagli importanti.")


AVVISO_TRIAGE_GUASTO = ("Il controllo preliminare della richiesta non è riuscito (il modello non ha risposto nel "
                        "formato atteso): ho scritto il codice senza, quindi eventuali premesse errate o dati "
                        "mancanti non sono stati segnalati.")


def _messaggi(richiesta: str, storia: list[dict], nota: str = "") -> list[dict]:
    sistema = PROMPT_SISTEMA + (f"\n\n{nota}" if nota else "")
    return [{"role": "system", "content": sistema}, *storia[-6:],
            {"role": "user", "content": richiesta}]


def risolvi(motore, modello: str, richiesta: str, storia: list[dict] | None = None, *,
            modalita: str | None = None, n: int | None = None, max_token: int = 6144, esegui=None,
            docker=None, triage: bool = True, num_ctx: int | None = None, traccia=None, progetto: str = ""):
    """Generatore di eventi: {"tipo": "stato", "testo", "passo", "passi"} ...
    {"tipo": "risultato", "testo", "dettagli", "avvisi"}.

    «avvisi»: quelli degli eventi di fine del modello (prompt troncato, risposta tagliata), senza
    doppioni, e la riparazione fallita. `traccia`: la callback dello scheletro
    (vestiti.traccia_di) che chiude il socket se l'utente ferma la risposta.

    `modalita`: "rapida" (default, anche per valori sconosciuti) = 1 candidato, verificato e
    riparato se fallisce; "approfondita" = 3 candidati a confronto. `n` esplicito vince sulla
    modalità (prove e banchi). Senza Docker si scrive comunque un candidato solo.

    Con `triage` (default) una chiamata leggera controlla prima premesse e dati: se la
    richiesta va chiarita si risponde con il chiarimento, senza candidati né Docker.

    `num_ctx` (finestra minima, dal manifest o dalla conversazione): triage e candidati
    usano tutti la stessa finestra a gradini, almeno `num_ctx`, così Ollama non ricarica il
    modello fra una chiamata e l'altra; la riparazione sale di gradino solo se serve. La
    finestra più grande usata finisce in `dettagli["num_ctx"]`. None = finestra calcolata
    da motori.py chiamata per chiamata (comportamento precedente).

    `progetto` (Blocco 1): istruzioni e file del progetto della conversazione, già nel budget di
    caratteri dello scheletro; si aggiungono alle istruzioni di sistema di ogni chiamata."""
    storia = storia or []
    progetto = (progetto or "").strip()
    extra_progetto = [{"role": "system", "content": progetto}] if progetto else None
    modalita = modalita_valida(modalita)
    esito_triage = None
    finestra = None
    avvisi: list[str] = []

    def raccogli(fine: dict | None) -> None:
        avvisi.extend(a for a in (fine or {}).get("avvisi") or [] if a not in avvisi)
    storia, omessi = storia_compatta(storia, richiesta, max_token, extra=extra_progetto)
    if omessi:
        avvisi.append(avviso_storia(omessi))
    if num_ctx:
        finestra = finestra_a_gradini(stima_token(_messaggi(richiesta, storia, progetto)), max_token, num_ctx)
    docker = docker_disponibile() if docker is None else docker
    esegui = esegui or _esegui_docker
    n = n or MODALITA[modalita]["candidati"]
    n = n if docker else 1     # senza esecuzione non c'è modo di scegliere: un candidato solo
    etichetta = etichetta_modalita(modalita, n)
    base = {"modalita": modalita, "candidati": n, "etichetta": etichetta}
    # Avanzamento per la pagina: un passo per triage, candidato e verifica (+1 se si ripara).
    passi = int(triage) + n + int(bool(docker))
    passo = 0

    def stato(testo):
        nonlocal passo
        passo += 1
        return {"tipo": "stato", "testo": f"{etichetta} · {testo}", "passo": passo, "passi": passi}

    if triage:
        yield stato(STATO_TRIAGE)
        esito_triage = _triage(motore, modello, richiesta, storia, finestra=finestra, traccia=traccia,
                               **({"progetto": "\n\n" + progetto} if progetto else {}))
        if not esito_triage.get("valido", True):
            avvisi.append(AVVISO_TRIAGE_GUASTO)
        if not esito_triage["procedi"]:
            yield {"tipo": "risultato", "testo": formatta_chiarimento(esito_triage),
                   "dettagli": {"verificato": False, "chiarimento": True, "triage": esito_triage,
                                "num_ctx": finestra, **base}, "avvisi": avvisi}
            return
    # Il blocco del progetto viaggia con la nota del triage: arriva a candidati e riparazione.
    nota = "\n\n".join(x for x in (progetto, _nota_generazione(esito_triage)) if x)
    if finestra:
        # La nota del triage allunga il prompt: si ricontrolla, senza mai scendere.
        finestra = finestra_a_gradini(stima_token(_messaggi(richiesta, storia, nota)), max_token, finestra)
    candidati = []
    for i in range(1, n + 1):
        yield stato("Scrivo la soluzione…" if n == 1 else f"Scrivo la soluzione {i} di {n}…")
        temperatura = 0.2 if i == 1 else 0.8
        try:
            testo, fine = chat_completa(motore, modello, _messaggi(richiesta, storia, nota),
                                        temperatura=temperatura, max_token=max_token, finestra=finestra,
                                        **_kw_traccia(traccia))
        except Exception as e:  # noqa: BLE001 — un candidato fallito non ferma gli altri
            candidati.append(Candidato(i, errore=f"modello: {e}"))
            continue
        raccogli(fine)
        codice, test, spieg = estrai_blocchi(testo)
        c = Candidato(i, codice, test, spieg)
        if not c.valido:
            c.errore = "la risposta non contiene i due blocchi soluzione.py e test_soluzione.py"
            c.spiegazione = testo
        if fine.get("motivo") == "length":
            c.errore = (c.errore or "") + " (risposta tagliata dal limite di generazione)"
        candidati.append(c)

    if not any(c.valido for c in candidati):
        dettagli = "; ".join(f"candidato {c.indice}: {c.errore}" for c in candidati)
        grezzo = next((c.spiegazione for c in candidati if c.spiegazione), "")
        yield {"tipo": "risultato", "testo": (grezzo + "\n\n" if grezzo else "") +
               f"> ⚠ Nessun candidato nel formato atteso ({dettagli}). Il codice non è stato verificato.",
               "dettagli": {"verificato": False, "scartati": _scartati(candidati), "triage": esito_triage,
                            "num_ctx": finestra, **base}, "avvisi": avvisi}
        return

    if not docker:
        c = scegli(candidati)
        yield {"tipo": "risultato",
               "testo": _formatta(c, candidati, set(), verificato=False, triage=esito_triage, etichetta=etichetta),
               "dettagli": {"verificato": False, "motivo": "docker assente", "triage": esito_triage,
                            "simulazione": e_stub(c.codice), "stub": _stub(candidati), "num_ctx": finestra, **base},
               "artefatti": artefatti_di(c), "avvisi": avvisi}
        return

    yield stato("Provo la soluzione con i suoi test, in un ambiente isolato…" if n == 1 else
                f"Metto alla prova le {n} soluzioni con tutti i test, in un ambiente isolato…")
    valuta_incrociata(candidati, esegui)
    migliore = scegli(candidati)

    if da_riparare(migliore):
        passi += 1
        yield stato("Alcuni test non passano: correggo la soluzione…" if n == 1 else
                    f"La soluzione {migliore.indice} non supera tutti i suoi test: la correggo…")
        riparato, finestra, fine_riparazione = _ripara(motore, modello, richiesta, migliore, max_token, storia,
                                                       nota, finestra, traccia=traccia, progetto=progetto)
        raccogli(fine_riparazione)
        resta = "resta la soluzione migliore fra quelle scritte, con i test che non passa."
        tagliata = fine_riparazione.get("motivo") == "length"
        if riparato is None:
            avvisi.append(f"La correzione automatica non è riuscita (il modello non ha risposto): {resta}")
        elif not riparato.codice:
            avvisi.append("La correzione automatica non è riuscita (la risposta non conteneva soluzione.py"
                          + (", tagliata dal limite di generazione" if tagliata else "") + f"): {resta}")
        else:
            if not riparato.test:
                # Correzione parziale: il codice c'è, i test no. Si prova lo stesso con la giuria
                # congelata, e i test da mostrare e scaricare restano quelli del candidato corretto.
                riparato.test = migliore.test
                avvisi.append("La correzione ha riscritto solo soluzione.py"
                              + (" (risposta tagliata dal limite di generazione)" if tagliata else "")
                              + ": l'ho provata con i test già scritti.")
            # Giuria congelata: il riparato si misura solo sui test dei candidati originali,
            # senza riscrivere gli esiti degli altri e senza poter aggiungere test suoi facili.
            giuria = {f"test_c{c.indice}.py": c.test for c in candidati if c.valido}
            esito = esegui({"soluzione.py": riparato.codice, **giuria}, [n[:-3] for n in giuria])
            riparato.esiti = {n: t.get("esito") for n, t in (esito.get("test") or {}).items()}
            if merito(riparato) > merito(migliore):          # codice vero prima, poi i test superati
                candidati.append(riparato)
                migliore = riparato
            else:
                avvisi.append(f"La correzione automatica non ha migliorato i test ({punteggio(riparato)}/"
                              f"{len(riparato.esiti)} contro {punteggio(migliore)}/{len(migliore.esiti)}): "
                              "l'ho scartata e " + resta)

    # Una simulazione scelta perché lo erano tutte non è codice verificato, qualunque sia il conto.
    dettagli = {"verificato": not e_stub(migliore.codice), "simulazione": e_stub(migliore.codice),
                "stub": _stub(candidati), "scelto": migliore.indice,
                "punteggi": {c.indice: punteggio(c) for c in candidati if c.esiti},
                "scartati": _scartati(candidati), "triage": esito_triage, "num_ctx": finestra, **base}
    rilancio = rilancio_consigliato(migliore, modalita, n, richiesta)
    if rilancio is not None:
        dettagli["rilancio_consigliato"] = rilancio
    yield {"tipo": "risultato",
           "testo": _formatta(migliore, candidati, test_discriminanti(candidati), verificato=True,
                              triage=esito_triage, etichetta=etichetta),
           "dettagli": dettagli,
           "artefatti": artefatti_di(migliore), "avvisi": avvisi}


def artefatti_di(c: Candidato) -> list[dict]:
    """I file della soluzione scelta, da scaricare: lo scheletro li salva e mette i pulsanti
    sotto la risposta (verice/artefatti.py). Nessun file se la soluzione non è valida."""
    if not c.valido:
        return []
    file = [{"nome": "soluzione.py", "contenuto": c.codice, "mime": "text/x-python"}]
    if c.test:
        file.append({"nome": "test_soluzione.py", "contenuto": c.test, "mime": "text/x-python"})
    return file


def _stub(candidati: list[Candidato]) -> list[int]:
    """Gli indici dei candidati riconosciuti come simulazioni o segnaposto."""
    return [c.indice for c in candidati if c.valido and e_stub(c.codice)]


def _scartati(candidati: list[Candidato]) -> list[dict]:
    """Le risposte scartate si conservano (troncate): senza, la causa resta un'ipotesi."""
    return [{"indice": c.indice, "errore": c.errore, "risposta": (c.spiegazione or "")[:4000]}
            for c in candidati if not c.valido]


def _kw_traccia(traccia) -> dict:
    return {"traccia": traccia} if traccia is not None else {}


def _ripara(motore, modello, richiesta, c: Candidato, max_token, storia=None, nota="",
            finestra: int | None = None, traccia=None, progetto: str = "") -> tuple[Candidato | None, int | None, dict]:
    """(candidato riparato o None, finestra usata, evento di fine del modello). Con una finestra
    fissa si sale di gradino solo se il codice e i test da correggere non ci stanno più. None se
    il modello non ha risposto: l'errore va nel log e risolvi() lo dice sotto la risposta."""
    falliti = falliti_propri(c)[:8]
    motivo = ("Questi test non passano: " + ", ".join(falliti) if falliti
              else f"L'esecuzione non è andata a buon fine ({c.errore or 'nessun test eseguito'})"
              if c.errore or not c.esiti else "")
    if e_stub(c.codice):
        motivo = ("La soluzione è una simulazione o un segnaposto, non un'implementazione reale: "
                  + "; ".join(funzioni_stub(c.codice)) + ". Implementala davvero con la libreria standard: "
                  "lo script può leggere i file dal percorso indicato, i test li creano in una cartella "
                  "temporanea" + (". " + motivo if motivo else ""))
    turno = [
        {"role": "assistant", "content": f"```python file=soluzione.py\n{c.codice}```\n\n"
                                         f"```python file=test_soluzione.py\n{c.test}```"},
        {"role": "user", "content": motivo +
         ". Correggi soluzione.py (correggi test_soluzione.py solo se il test contraddice la richiesta). "
         "Rispondi di nuovo con i due blocchi completi."}]
    # Il codice e i test da correggere allungano il prompt: la storia si ripota con loro dentro.
    storia, _ = storia_compatta(storia or [], richiesta, max_token,
                                extra=turno + ([{"role": "system", "content": progetto}] if progetto else []))
    messaggi = _messaggi(richiesta, storia, nota) + turno
    if finestra:
        finestra = finestra_a_gradini(stima_token(messaggi), max_token, finestra)
    try:
        testo, fine = chat_completa(motore, modello, messaggi, temperatura=0.2, max_token=max_token,
                                    finestra=finestra, **_kw_traccia(traccia))
    except Exception:  # noqa: BLE001 — senza riparazione resta il candidato migliore
        _log.warning("riparazione del candidato %s fallita", c.indice, exc_info=True)
        return None, finestra, {}
    codice, test, spieg = estrai_blocchi(testo)
    return Candidato(c.indice * 10, codice, test, spieg or c.spiegazione, riparato=True), finestra, fine or {}


AVVISO_SIMULAZIONE = ("Attenzione: il modello ha restituito una simulazione/segnaposto invece di "
                      "un'implementazione reale (prova un modello più capace o precisa la richiesta).")


def _elenco(voci: list[str]) -> str:
    """Le voci separate da «; », con un solo punto finale anche se l'ultima ne ha già uno."""
    return "; ".join(v.strip().rstrip(".") for v in voci) + "."


def _formatta(c: Candidato, candidati: list[Candidato], discriminanti: set[str], verificato: bool,
             triage: dict | None = None, etichetta: str = "") -> str:
    tag = f" ({etichetta})" if etichetta else ""
    righe = []
    if c.spiegazione:
        righe += [c.spiegazione, ""]
    righe += ["```python", c.codice.rstrip(), "```", ""]
    finte = funzioni_stub(c.codice) if e_stub(c.codice) else []
    nessun_test_caricato = verificato and c.esiti and all("." not in n for n in c.esiti)
    if finte:
        # Scelta solo perché lo erano tutti i candidati: niente «supera N test», che sembrerebbe un successo.
        righe.append(f"> ⚠ **{AVVISO_SIMULAZIONE}**{tag} Funzioni finte: " + "; ".join(f"`{x}`" for x in finte)
                     + (f". I test superati ({punteggio(c)}/{len(c.esiti)}) non contano: verificano la "
                        "simulazione, non la richiesta." if c.esiti else "."))
    elif nessun_test_caricato:
        dettaglio = next(iter(c.errori_import.values()), "")
        righe.append(f"> ⚠ **Non verificato{tag}:** nessun file di test si è caricato, quindi nessun test è "
                     f"stato eseguito. Primo errore: `{dettaglio.strip().splitlines()[-1] if dettaglio.strip() else '?'}`")
    elif verificato and not c.esiti:
        righe.append(f"> ⚠ **Non verificato{tag}:** l'esecuzione dei test non ha prodotto esiti"
                     f"{' (' + c.errore + ')' if c.errore else ''}.")
    elif verificato:
        tot = len(c.esiti)
        propri = [n for n in c.esiti if _suo(c, n)]
        propri_ok = sum(1 for n in propri if c.esiti[n] == "passato")
        originali = [x for x in candidati if x.valido and not x.riparato]
        if len(originali) <= 1:
            # Un candidato solo (Rapida): niente «scelto 1 su 1» né «test di tutti i candidati».
            riepilogo = (f"**Verifica{tag}:** {'dopo una correzione, ' if c.riparato else ''}"
                         f"supera {punteggio(c)}/{tot} test")
        else:
            riepilogo = (f"**Verifica{tag}:** scelto il candidato {'riparato' if c.riparato else c.indice} "
                         f"su {len(originali)}: supera {punteggio(c)}/{tot} test di tutti i candidati")
            if propri:
                riepilogo += f" ({propri_ok}/{len(propri)} dei suoi)"
        righe.append(riepilogo + ". Eseguito in un ambiente isolato, senza rete.")
        falliti = [n for n, e in c.esiti.items() if e != "passato"]
        confrontati = len([x for x in candidati if x.esiti])
        if falliti:
            # «Fallito da tutti» dice qualcosa sul test solo se i candidati confrontati sono almeno 2.
            sospetti = [n for n in falliti if n not in discriminanti] if confrontati >= 2 else []
            righe.append(f"⚠ Test non superati: {len(falliti)}"
                         + (f", di cui {len(sospetti)} falliti da tutti i candidati (forse è sbagliato il test)"
                            if sospetti else "") + ".")
    scartati = [x for x in candidati if not x.valido]
    if scartati:
        righe.append(f"⚠ Candidati scartati: {len(scartati)} — "
                     + "; ".join(f"{x.indice}: {x.errore}" for x in scartati) + ".")
    if not verificato:
        righe.append(f"> ⚠ **Non verificato{tag}:** Docker non è disponibile, quindi il codice non è stato "
                     "eseguito. Avvia Docker Desktop per la verifica automatica.")
    triage = triage or {}
    if triage.get("limiti_sandbox"):
        righe.append("> ⚠ **Limiti di verifica in sandbox:** " + _elenco(triage["limiti_sandbox"])
                     + " Queste parti non sono state eseguite né testate: i test coprono solo la logica.")
    da_confermare = triage.get("dati_mancanti", []) + triage.get("premesse_errate", [])
    if da_confermare:
        righe.append("> ⚠ **Da confermare:** " + _elenco(da_confermare)
                     + " Non chiariti dall'utente: al modello è stato chiesto di metterli in costanti «DA "
                     "CONFERMARE»; controlla i valori prima di usare il codice.")
    righe += ["", "<details><summary>Test scritti dal modello</summary>", "",
              "```python", (c.test or "").rstrip(), "```", "", "</details>"]
    return "\n".join(righe)
