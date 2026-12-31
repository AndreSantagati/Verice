"""
Verifiche deterministiche che servono sia al nucleo sia ai vestiti.

Perché qui: la calibrazione usava il controllo anti-stub del Programmatore e documenti_mirati il
mascheramento dei segreti del Vulnerability Scanner, cioè il nucleo importava due vestiti. La
direzione giusta è una sola: i vestiti importano il nucleo, mai il contrario (lo controlla
tests/test_verice_utilita_verifica.py).

- `funzioni_stub`, `e_stub`: le implementazioni finte, dall'albero sintattico, senza eseguire nulla;
- `carica_regole`, `valida_regole`, `Libreria`: le regole di `regole_sicurezza.json` e il
  mascheramento dei segreti che ne deriva (`Libreria.maschera`). I controlli con nome sono elencati
  in CONTROLLI e implementati dallo Scanner (`vestiti/vuln_scanner/motore_scan.py`).

Solo libreria standard, nessuna rete, nessun import da altri moduli di Verice.
"""
import ast
import functools
import json
import re
from pathlib import Path

# ---------- regole di sicurezza e mascheramento dei segreti ----------

PERCORSO_REGOLE = Path(__file__).with_name("regole_sicurezza.json")
CATEGORIE = ("segreti", "injection", "deserializzazione", "crittografia", "configurazione", "dipendenze")
SEVERITA = ("critica", "alta", "media", "bassa")
ORDINE_SEVERITA = {s: i for i, s in enumerate(SEVERITA)}
CONTROLLI = ("eval_exec", "subprocess_shell", "os_system", "sql_costruita", "pickle_loads", "yaml_load_insicuro",
             "hash_debole", "tls_non_verificato", "debug_attivo", "bind_tutte_interfacce", "path_traversal",
             "requirements_senza_pin")
MIN_REGOLE = 20


class ErroreRegole(ValueError):
    """regole_sicurezza.json non conforme."""


_ID = re.compile(r"^[a-z][a-z0-9_]{2,47}$")


def valida_regole(dati) -> dict:
    """Le regole se sono conformi (con le espressioni già compilate in `_re`), altrimenti ErroreRegole."""
    if not isinstance(dati, dict) or dati.get("versione") != 1:
        raise ErroreRegole("serve un oggetto con «versione»: 1")
    regole = dati.get("regole")
    if not isinstance(regole, list) or len(regole) < MIN_REGOLE:
        raise ErroreRegole(f"«regole» dev'essere una lista di almeno {MIN_REGOLE} voci")
    visti = set()
    for r in regole:
        if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not _ID.fullmatch(r["id"]):
            raise ErroreRegole("ogni regola vuole un «id» valido (minuscole, cifre e _)")
        dove = f"regola {r['id']}"
        if r["id"] in visti:
            raise ErroreRegole(f"{dove}: id ripetuto")
        visti.add(r["id"])
        for chiave, massimo in (("titolo", 80), ("rimedio_base", 400)):
            if not isinstance(r.get(chiave), str) or not r[chiave].strip() or len(r[chiave]) > massimo:
                raise ErroreRegole(f"{dove}: «{chiave}» dev'essere un testo di 1-{massimo} caratteri")
        if r.get("categoria") not in CATEGORIE:
            raise ErroreRegole(f"{dove}: «categoria» fra {', '.join(CATEGORIE)}")
        if r.get("severita") not in SEVERITA:
            raise ErroreRegole(f"{dove}: «severita» fra {', '.join(SEVERITA)}")
        if not isinstance(r.get("cwe"), str) or not re.fullmatch(r"CWE-\d{1,4}", r["cwe"]):
            raise ErroreRegole(f"{dove}: «cwe» nella forma CWE-123")
        est = r.get("estensioni")
        if not isinstance(est, list) or not est or not all(isinstance(e, str) and e.strip() for e in est):
            raise ErroreRegole(f"{dove}: «estensioni» dev'essere una lista non vuota")
        if ("pattern" in r) == ("controllo" in r):
            raise ErroreRegole(f"{dove}: serve uno e uno solo fra «pattern» e «controllo»")
        if "controllo" in r and r["controllo"] not in CONTROLLI:
            raise ErroreRegole(f"{dove}: controllo sconosciuto {r['controllo']!r}")
        for chiave in ("pattern", "escludi"):
            if chiave in r:
                if not isinstance(r[chiave], str) or not r[chiave]:
                    raise ErroreRegole(f"{dove}: «{chiave}» dev'essere un'espressione regolare")
                try:
                    re.compile(r[chiave])
                except re.error as e:
                    raise ErroreRegole(f"{dove}: «{chiave}» non è un'espressione regolare valida ({e})") from e
    return dati


def carica_regole(percorso: Path = PERCORSO_REGOLE) -> dict:
    try:
        dati = json.loads(Path(percorso).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ErroreRegole(f"{Path(percorso).name} illeggibile: {e}") from e
    return valida_regole(dati)


ESTENSIONI_CODICE = {".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".sh", ".bash", ".zsh", ".php", ".rb",
                     ".go", ".java", ".cs", ".ps1", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".rs", ".kt", ".kts",
                     ".swift", ".scala", ".lua", ".pl", ".pm", ".r", ".dart", ".vue", ".svelte"}


# «requirements.md» è un testo che parla di requisiti, non un elenco di pacchetti.
_ESTENSIONI_TESTI = {".md", ".markdown", ".rst", ".adoc", ".html", ".htm", ".pdf", ".docx", ".odt"}


def applicabile(regola: dict, nome: str) -> bool:
    """La regola vale per un file con questo nome (senza cartelle)?"""
    b = nome.lower()
    for e in regola["estensioni"]:
        e = e.lower()
        if e == "*":
            return True
        if e.startswith("."):
            if b.endswith(e) or b == e or b.startswith(e + "."):
                return True
        # «requirements-dev.txt» sì, «requirements.py» no: è un modulo Python con quel nome.
        elif b == e or (b.startswith(e) and Path(b).suffix not in ESTENSIONI_CODICE | _ESTENSIONI_TESTI):
            return True
    return False


class Libreria:
    """Le regole compilate una volta, più il mascheramento dei segreti che ne deriva."""

    def __init__(self, dati: dict):
        self.dati = dati
        self.regole = dati["regole"]
        self.per_id = {r["id"]: r for r in self.regole}
        self._re = {r["id"]: re.compile(r["pattern"]) for r in self.regole if "pattern" in r}
        self._escludi = {r["id"]: re.compile(r["escludi"]) for r in self.regole if "escludi" in r}
        # Mascheramento: le regole dei segreti e quelle con il gruppo «segreto».
        self._maschere = [self._re[r["id"]] for r in self.regole if "pattern" in r and
                          (r["categoria"] == "segreti" or "(?P<segreto>" in r["pattern"])]

    def maschera(self, testo: str) -> str:
        """Il testo con i segreti riconosciuti sostituiti da «abcd…[nascosto]» (solo 4 caratteri
        visibili) e le righe che sembrano il corpo di una chiave privata nascoste per intero."""
        if not testo:
            return testo or ""

        def sostituisci(m):
            if "segreto" in m.re.groupindex and m.group("segreto"):
                s, (a, b) = m.group("segreto"), m.span("segreto")
                testo_m = m.group(0)
                return testo_m[:a - m.start()] + _nascondi(s) + testo_m[b - m.start():]
            return _nascondi(m.group(0))
        for r in self._maschere:
            testo = r.sub(sostituisci, testo)
        return re.sub(r"(?m)^([ \t]*)[A-Za-z0-9+/]{40,}={0,2}[ \t]*$", r"\1[nascosto]", testo)


def _nascondi(s: str) -> str:
    return (s[:4] + "…[nascosto]") if len(s) >= 12 else "[nascosto]"


@functools.lru_cache(maxsize=1)
def _mascheratore():
    from .epistemic.store import SecretMasker    # qui dentro: quel modulo importa questo
    return SecretMasker()


def nascondi_segreti(testo: str) -> str:
    """Il testo di un file da dare a un modello, con le credenziali nascoste come nelle fonti dell'audit."""
    return _mascheratore()(testo)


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
