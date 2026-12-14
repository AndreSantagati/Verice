"""
Grafo relazionale deterministico di una repository (Programmatore v2, «Analisi repo").

Niente modello e niente dipendenze: `ast` per Python, espressioni regolari leggere per
JavaScript/TypeScript, le stesse risposte per gli stessi file.

- Nodi: un file sorgente ciascuno, con righe, byte, linguaggio e, per Python, classi, funzioni,
  funzioni troppo lunghe o complesse, `except:` nudi, argomenti mutabili di default, TODO/FIXME.
- Archi, solo fra file interni alla repo:
  «importa»  A importa B (import assoluti risolti sulle radici dei sorgenti, relativi `.x`/`..x`
             in Python, `./` e `../` in JS/TS). `pigro`: tutti gli import fra A e B stanno dentro
             una funzione o sotto `if TYPE_CHECKING:` (non contano per i cicli);
  «chiama»   A usa simboli di primo livello di B (chiamate e riferimenti), con l'elenco dei simboli;
  «testa»    un file di test importa B o ne porta il nome (test_b.py, b_test.py, b.test.ts).
- Analisi: fan-in/fan-out e PageRank sugli import fra file non di test, cicli (Tarjan, una DFS
  deterministica, e per ogni componente il ciclo più corto dal nodo minore), monoliti, snodi
  critici senza test, moduli orfani (nessun arco entrante e non punti d'ingresso).
- `seleziona_contesto`: che cosa mandare al modello dentro un budget di caratteri, in modalità
  «panoramica» (mappa + file più importanti) o «mirata» (file in focus + intorno a 1-2 salti).

⚠ Limiti noti, dichiarati anche nel rapporto: import dinamici (importlib, plugin caricati per
nome, `require(variabile)`) non si vedono, quindi «orfano» vuol dire «potenzialmente orfano»; in
JS/TS le chiamate si contano solo per gli import con nome e la risoluzione segue solo i percorsi
relativi (niente alias di tsconfig né pacchetti del monorepo).
"""
import ast
import posixpath
import re
import sys
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from ..vuln_scanner import motore_scan as MS

# ---------- soglie (costanti con nome: valori scelti, non misurati) ----------
MAX_RIGHE_FUNZIONE = 60
MAX_COMPLESSITA = 10           # complessità ciclomatica (McCabe) oltre cui una funzione è «complessa»
MAX_ANNIDAMENTO = 4            # blocchi di controllo annidati
MONOLITE_RIGHE = 600           # righe oltre cui un file è monolitico da solo
MONOLITE_RIGHE_ACCOPPIATO = 300
MONOLITE_ACCOPPIAMENTO = 6     # fan-in + fan-out che, con MONOLITE_RIGHE_ACCOPPIATO righe, fa un monolite
ALTO_ACCOPPIAMENTO = 10
SNODO_FAN_IN = 3               # fan-in da cui un file senza test è uno snodo critico
SNODO_COMPLESSITA = 15
MAX_CICLI = 20
MAX_RIGHE_USO = 30             # righe ricordate per ogni simbolo usato (intorno dei chiamanti)
MAX_RIGA_CONTESTO = 400        # caratteri per riga di sorgente mandata al modello
SMORZAMENTO = 0.85             # PageRank

LINGUAGGI = {".py": "python", ".pyi": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
             ".jsx": "javascript", ".ts": "typescript", ".tsx": "typescript", ".vue": "vue", ".svelte": "svelte"}
ESTENSIONI_SORGENTE = frozenset(MS.ESTENSIONI_CODICE) | {".pyi"}
_EST_JS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
PUNTI_INGRESSO = {"__main__.py", "main.py", "app.py", "cli.py", "plugin.py", "__init__.py", "setup.py", "conftest.py",
                  "manage.py", "wsgi.py", "asgi.py", "index.js", "index.ts", "index.tsx", "main.js", "main.ts",
                  "main.tsx", "server.js", "server.ts", "vite.config.ts", "vite.config.js"}
_TODO = re.compile(r"\b(TODO|FIXME|XXX|HACK)\b")


def linguaggio_di(percorso: str) -> str:
    est = PurePosixPath(percorso).suffix.lower()
    return LINGUAGGI.get(est, est[1:] if est else "testo")


def e_sorgente(percorso: str) -> bool:
    return PurePosixPath(percorso).suffix.lower() in ESTENSIONI_SORGENTE


def e_test(percorso: str) -> bool:
    p = PurePosixPath(percorso)
    nome = p.name.lower()
    if p.suffix == ".py":
        return nome.startswith("test_") or nome.endswith("_test.py") or nome == "conftest.py"
    if p.suffix in _EST_JS:
        return bool(re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", nome)) or "__tests__" in p.parts
    return False


def nome_base_test(percorso: str) -> str | None:
    """Il nome del modulo che il test prende di mira per nome: test_foo.py e foo_test.py → foo,
    foo.test.ts → foo. None per conftest e per i file non di test."""
    nome = PurePosixPath(percorso).name
    if nome == "conftest.py":
        return None
    if m := re.fullmatch(r"test_(.+)\.py", nome):
        return m[1]
    if m := re.fullmatch(r"(.+)_test\.py", nome):
        return m[1]
    if m := re.fullmatch(r"(.+)\.(?:test|spec)\.[cm]?[jt]sx?", nome):
        return m[1]
    return None


# ---------- Python ----------

def _complessita(fn) -> tuple[int, int]:
    """(complessità ciclomatica, annidamento massimo) di una funzione, senza le funzioni e le
    classi annidate (si misurano da sole). Gli «elif» non aumentano l'annidamento."""
    stato = {"c": 1, "max": 0}
    blocchi = (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try, getattr(ast, "TryStar", ast.Try),
               getattr(ast, "Match", ast.If))

    def giro(nodo, prof):
        for figlio in ast.iter_child_nodes(nodo):
            if isinstance(figlio, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(figlio, ast.If):
                se_if(figlio, prof)
                continue
            p = prof
            if isinstance(figlio, blocchi):
                p = prof + 1
                stato["max"] = max(stato["max"], p)
                if isinstance(figlio, (ast.For, ast.AsyncFor, ast.While)):
                    stato["c"] += 1
            elif isinstance(figlio, (ast.ExceptHandler, ast.IfExp)):
                stato["c"] += 1
            elif isinstance(figlio, ast.BoolOp):
                stato["c"] += len(figlio.values) - 1
            elif isinstance(figlio, ast.comprehension):
                stato["c"] += 1 + len(figlio.ifs)
            elif type(figlio).__name__ == "match_case":
                stato["c"] += 1
            giro(figlio, p)

    def se_if(nodo, prof):
        stato["c"] += 1
        p = prof + 1
        stato["max"] = max(stato["max"], p)
        giro(ast.Expr(nodo.test), prof)
        for s in nodo.body:
            giro(ast.Module([s], []), p)
        if len(nodo.orelse) == 1 and isinstance(nodo.orelse[0], ast.If):
            se_if(nodo.orelse[0], prof)            # elif: stesso livello
        else:
            for s in nodo.orelse:
                giro(ast.Module([s], []), p)
    giro(fn, 0)
    return stato["c"], stato["max"]


def _firma(fn) -> str:
    a = fn.args
    nomi = [x.arg for x in (*a.posonlyargs, *a.args)]
    if a.vararg:
        nomi.append("*" + a.vararg.arg)
    elif a.kwonlyargs:
        nomi.append("*")
    nomi += [x.arg for x in a.kwonlyargs]
    if a.kwarg:
        nomi.append("**" + a.kwarg.arg)
    pre = "async def" if isinstance(fn, ast.AsyncFunctionDef) else "def"
    return f"{pre} {fn.name}({', '.join(nomi)})"


_MUTABILI = {"list", "dict", "set", "defaultdict", "bytearray", "OrderedDict", "deque"}


def _mutabile(nodo) -> bool:
    if isinstance(nodo, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)):
        return True
    return isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id in _MUTABILI


def _catena(nodo) -> str | None:
    """«a.b.c» per una catena di Name/Attribute, altrimenti None."""
    parti = []
    while isinstance(nodo, ast.Attribute):
        parti.append(nodo.attr)
        nodo = nodo.value
    if not isinstance(nodo, ast.Name):
        return None
    parti.append(nodo.id)
    return ".".join(reversed(parti))


def _type_checking(test) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or \
        (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def analizza_python(testo: str) -> dict:
    """Le misure di un file Python. Con un errore di sintassi: solo righe e TODO, ed «errore_sintassi»."""
    info = {"classi": [], "funzioni": [], "firme": [], "funzioni_problematiche": [], "except_nudi": [],
            "default_mutabili": [], "simboli": set(), "righe_simboli": {}, "import": [], "usi": {}, "usi_attr": {},
            "errore_sintassi": False, "script": False}
    try:
        albero = ast.parse(testo)
    except (SyntaxError, ValueError):
        info["errore_sintassi"] = True
        return info
    for s in albero.body:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            info["funzioni"].append(s.name)
            info["firme"].append({"firma": _firma(s), "riga": s.lineno})
            info["simboli"].add(s.name)
            info["righe_simboli"].setdefault(s.name, s.lineno)
        elif isinstance(s, ast.ClassDef):
            metodi_nodi = [m for m in s.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
            metodi = [m.name for m in metodi_nodi]
            info["classi"].append(s.name)
            info["firme"].append({"firma": f"class {s.name}" + (f": {', '.join(metodi[:12])}" if metodi else ""),
                                  "riga": s.lineno})
            info["simboli"].add(s.name)
            info["righe_simboli"].setdefault(s.name, s.lineno)
            for m in metodi_nodi:
                info["righe_simboli"].setdefault(m.name, m.lineno)
                info["righe_simboli"].setdefault(f"{s.name}.{m.name}", m.lineno)
        elif isinstance(s, ast.Assign):
            info["simboli"].update(t.id for t in s.targets if isinstance(t, ast.Name))
        elif isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name):
            info["simboli"].add(s.target.id)
        elif isinstance(s, ast.ImportFrom):              # ri-esportazioni (tipiche di __init__.py)
            info["simboli"].update(a.asname or a.name for a in s.names if a.name != "*")
        elif isinstance(s, ast.If) and _catena(s.test.left if isinstance(s.test, ast.Compare) else s.test) == "__name__":
            info["script"] = True

    def visita(nodo, in_funzione: bool, pigro_tipo: bool, classe: str = ""):
        for figlio in ast.iter_child_nodes(nodo):
            if isinstance(figlio, (ast.FunctionDef, ast.AsyncFunctionDef)):
                c, prof = _complessita(figlio)
                righe = (figlio.end_lineno or figlio.lineno) - figlio.lineno + 1
                motivi = []
                if righe > MAX_RIGHE_FUNZIONE:
                    motivi.append(f"{righe} righe")
                if c > MAX_COMPLESSITA:
                    motivi.append(f"complessità {c}")
                if prof > MAX_ANNIDAMENTO:
                    motivi.append(f"annidamento {prof}")
                nome = f"{classe}.{figlio.name}" if classe else figlio.name
                if motivi:
                    info["funzioni_problematiche"].append({"nome": nome, "riga": figlio.lineno, "righe": righe,
                                                           "complessita": c, "annidamento": prof,
                                                           "motivi": motivi})
                a = figlio.args
                for d in [*a.defaults, *(x for x in a.kw_defaults if x is not None)]:
                    if _mutabile(d):
                        info["default_mutabili"].append({"funzione": nome, "riga": d.lineno})
                visita(figlio, True, pigro_tipo)
                continue
            if isinstance(figlio, ast.ClassDef):
                visita(figlio, in_funzione, pigro_tipo, figlio.name if not in_funzione else "")
                continue
            if isinstance(figlio, ast.If) and _type_checking(figlio.test):
                for s in figlio.body:
                    visita(ast.Module([s], []), in_funzione, True, classe)
                for s in figlio.orelse:
                    visita(ast.Module([s], []), in_funzione, pigro_tipo, classe)
                continue
            if isinstance(figlio, ast.ExceptHandler) and figlio.type is None:
                info["except_nudi"].append(figlio.lineno)
            if isinstance(figlio, ast.Import):
                info["import"].append({"tipo": "import", "nomi": [(a.name, a.asname) for a in figlio.names],
                                       "modulo": None, "livello": 0, "riga": figlio.lineno,
                                       "pigro": in_funzione or pigro_tipo})
            elif isinstance(figlio, ast.ImportFrom):
                info["import"].append({"tipo": "from", "nomi": [(a.name, a.asname) for a in figlio.names],
                                       "modulo": figlio.module, "livello": figlio.level or 0,
                                       "riga": figlio.lineno, "pigro": in_funzione or pigro_tipo})
            elif isinstance(figlio, ast.Name) and isinstance(figlio.ctx, ast.Load):
                righe = info["usi"].setdefault(figlio.id, [])
                if len(righe) < MAX_RIGHE_USO:
                    righe.append(figlio.lineno)
            elif isinstance(figlio, ast.Attribute) and isinstance(figlio.ctx, ast.Load):
                c = _catena(figlio)
                if c:
                    righe = info["usi_attr"].setdefault(c, [])
                    if len(righe) < MAX_RIGHE_USO:
                        righe.append(figlio.lineno)
            visita(figlio, in_funzione, pigro_tipo, classe)
    visita(albero, False, False)
    return info


# ---------- JavaScript / TypeScript (regex leggere) ----------

_JS_TOKEN_COMMENTO = re.compile(
    r"""//[^\n]*|/\*[\s\S]*?\*/|'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`"""
)
_JS_IMPORT = re.compile(r"""^[ \t]*import\s+(?P<tipo>type\s+)?(?P<cosa>[\w*{}\s,$]+?)\s+from\s+['"](?P<da>[^'"\n]+)['"]""", re.M)
_JS_IMPORT_NUDO = re.compile(r"""^[ \t]*import\s+['"]([^'"\n]+)['"]""", re.M)
_JS_EXPORT_FROM = re.compile(r"""^[ \t]*export\s+(?P<tipo>type\s+)?(?:\*(?:\s+as\s+\w+)?|\{[^}]*\})\s+from\s+['"](?P<da>[^'"\n]+)['"]""", re.M)
_JS_REQUIRE = re.compile(r"""\brequire\(\s*['"]([^'"\n]+)['"]\s*\)""")
_JS_DINAMICO = re.compile(r"""\bimport\(\s*['"]([^'"\n]+)['"]\s*\)""")
_JS_EXPORT = re.compile(r"^[ \t]*export\s+(?:default\s+)?(?:async\s+)?(?:function\s*\*?|class|const|let|var)\s+([A-Za-z_$][\w$]*)", re.M)
_JS_FUNZIONE = re.compile(r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(([^)]*)\)|class\s+([A-Za-z_$][\w$]*))", re.M)


def _senza_commenti_js(testo: str) -> str:
    """Rimuove i commenti // e /* ... */ preservando i \\n per mantenere i numeri di riga."""
    def _sub(m):
        s = m.group(0)
        if s.startswith("//"):
            return ""
        if s.startswith("/*"):
            return "\n" * s.count("\n")
        return s
    return _JS_TOKEN_COMMENTO.sub(_sub, testo)


def _solo_tipi_js(cosa: str) -> bool:
    s = cosa.strip()
    if not s.startswith("{") or not s.endswith("}"):
        return False
    pezzi = [x.strip() for x in s[1:-1].split(",") if x.strip()]
    return bool(pezzi) and all(re.match(r"^type\s+", p) for p in pezzi)


def _locali_js(cosa: str) -> list[str]:
    """I nomi legati da un import: «def, { a, b as c }» → [def, a, c]; «* as ns» → [ns]."""
    nomi = []
    cosa = cosa.strip()
    graffe = re.search(r"\{([^}]*)\}", cosa)
    if graffe:
        for pezzo in graffe[1].split(","):
            pezzo = re.sub(r"^\s*type\s+", "", pezzo).strip()
            if pezzo:
                nomi.append(pezzo.split(" as ")[-1].strip())
        cosa = cosa[:graffe.start()] + cosa[graffe.end():]
    if m := re.search(r"\*\s+as\s+([\w$]+)", cosa):
        nomi.append(m[1])
        cosa = cosa.replace(m[0], "")
    nomi += [x.strip() for x in cosa.split(",") if re.fullmatch(r"[A-Za-z_$][\w$]*", x.strip())]
    return [n for n in nomi if n]


def _riga_di(testo: str, pos: int) -> int:
    return testo.count("\n", 0, pos) + 1


def analizza_js(testo: str) -> dict:
    pulito = _senza_commenti_js(testo)
    info = {"import": [], "simboli": set(), "righe_simboli": {}, "firme": [], "esportati": []}
    for m in _JS_IMPORT.finditer(pulito):
        pigro = bool(m["tipo"]) or _solo_tipi_js(m["cosa"])
        info["import"].append({"da": m["da"], "locali": [] if pigro else _locali_js(m["cosa"]),
                               "riga": _riga_di(pulito, m.start()), "pigro": pigro})
    for m in _JS_EXPORT_FROM.finditer(pulito):
        info["import"].append({"da": m["da"], "locali": [], "riga": _riga_di(pulito, m.start()),
                               "pigro": bool(m["tipo"])})
    for r in (_JS_IMPORT_NUDO, _JS_REQUIRE, _JS_DINAMICO):
        for m in r.finditer(pulito):
            info["import"].append({"da": m[1], "locali": [], "riga": _riga_di(pulito, m.start()),
                                   "pigro": r is _JS_DINAMICO})
    for m in _JS_EXPORT.finditer(pulito):
        info["simboli"].add(m[1])
        info["esportati"].append(m[1])
        info["righe_simboli"].setdefault(m[1], _riga_di(pulito, m.start()))
    for m in _JS_FUNZIONE.finditer(pulito):
        riga = _riga_di(pulito, m.start())
        if m[1]:
            info["firme"].append({"firma": f"function {m[1]}({' '.join(m[2].split())[:240]})", "riga": riga})
            info["righe_simboli"].setdefault(m[1], riga)
        elif m[3]:
            info["firme"].append({"firma": f"class {m[3]}", "riga": riga})
            info["righe_simboli"].setdefault(m[3], riga)
    return info


# ---------- costruzione del grafo ----------

@dataclass
class Grafo:
    nodi: dict                      # percorso → dati pubblici del nodo (finiscono nel JSON)
    archi: list                     # [{"da", "a", "tipo", ...}]
    analisi: dict                   # cicli, monoliti, snodi_senza_test, orfani, centrali
    # percorso → sorgente (NON mascherato). In Analisi repo da una cartella è una mappa che rilegge
    # dal disco solo i file chiesti (repo.TestiSuDisco): non iterarne i valori.
    testi: dict = field(default_factory=dict, repr=False)
    interni: dict = field(default_factory=dict, repr=False)   # percorso → dati grezzi (usi, import…)

    def archi_di(self, tipo: str) -> list[dict]:
        return [a for a in self.archi if a["tipo"] == tipo]

    def entranti(self, percorso: str, tipi=("importa", "chiama")) -> list[str]:
        return sorted({a["da"] for a in self.archi if a["a"] == percorso and a["tipo"] in tipi})

    def uscenti(self, percorso: str, tipi=("importa", "chiama")) -> list[str]:
        return sorted({a["a"] for a in self.archi if a["da"] == percorso and a["tipo"] in tipi})


def _dir(p: str) -> str:
    return posixpath.dirname(p)


def _prefisso_comune(a: str, b: str) -> int:
    pa, pb = a.split("/") if a else [], b.split("/") if b else []
    n = 0
    for x, y in zip(pa, pb):
        if x != y:
            break
        n += 1
    return n


def _mappa_moduli(percorsi: list[str], tutti: set[str]) -> dict[str, list[str]]:
    """nome puntato → file. Un file è importabile come «a.b.c» se la cartella che precede «a» è una
    radice dei sorgenti: la radice della repo o una cartella senza __init__.py (src/, tests/…)."""
    mappa: dict[str, list[str]] = {}
    for p in percorsi:
        if not p.endswith((".py", ".pyi")):
            continue
        parti = p[:-3 if p.endswith(".py") else -4].split("/")
        if parti[-1] == "__init__":
            parti = parti[:-1]
        if not parti:
            continue
        for i in range(len(parti)):
            prefisso = "/".join(parti[:i])
            if i and f"{prefisso}/__init__.py" in tutti:
                continue
            mappa.setdefault(".".join(parti[i:]), []).append(p)
    return {k: sorted(set(v)) for k, v in mappa.items()}


def _scegli(candidati: list[str], importatore: str) -> str | None:
    """Fra più file con lo stesso nome di modulo, il più vicino all'importatore; a parità l'ordine alfabetico."""
    if not candidati:
        return None
    d = _dir(importatore)
    return sorted(candidati, key=lambda c: (-_prefisso_comune(d, _dir(c)), c))[0]


def _modulo_in(base: str, nome: str, esistenti: set[str]) -> str | None:
    """Il file del modulo `nome` (puntato, relativo) dentro la cartella `base`, o None."""
    parti = (base.split("/") if base else []) + (nome.split(".") if nome else [])
    radice = "/".join(parti)
    prove = ([radice + ".py", radice + ".pyi"] if radice else []) + [(radice + "/" if radice else "") + "__init__.py"]
    return next((c for c in prove if c in esistenti), None)


def _assoluto(moduli: dict, nome: str, importatore: str) -> str | None:
    """Il file di un import assoluto. I nomi della libreria standard (json, logging, ast…) non si
    risolvono mai su un file della repo: una cartella senza __init__.py vale come radice dei
    sorgenti, e senza questa regola un «util/json.py» catturerebbe ogni «import json»."""
    if nome.split(".")[0] in sys.stdlib_module_names:
        return None
    return _scegli(moduli.get(nome, []), importatore)


def _risolvi_python(p: str, info: dict, moduli: dict, esistenti: set[str]):
    """[(destinazione, riga, pigro, legami)] dove legami: [(nome locale puntato, simbolo o None)]:
    simbolo None = il nome locale è il modulo stesso (per le chiamate «modulo.f()»)."""
    out = []
    cartella = _dir(p)
    for imp in info["import"]:
        if imp["tipo"] == "import":
            for nome, alias in imp["nomi"]:
                parti = nome.split(".")
                for k in range(len(parti), 0, -1):
                    dest = _assoluto(moduli, ".".join(parti[:k]), p)
                    if dest:
                        locale = alias or nome if k == len(parti) else (alias or ".".join(parti[:k]))
                        out.append((dest, imp["riga"], imp["pigro"], [(locale, None)]))
                        break
            continue
        # from … import …
        if imp["livello"]:
            base = cartella
            fuori = False
            for _ in range(imp["livello"] - 1):
                if not base:
                    fuori = True
                    break
                base = _dir(base)
            if fuori:
                continue
            modulo = _modulo_in(base, imp["modulo"] or "", esistenti)
            pacchetto = "/".join(x for x in [base, *(imp["modulo"] or "").split(".")] if x)
            for nome, alias in imp["nomi"]:
                sotto = _modulo_in(pacchetto, nome, esistenti) if nome != "*" else None
                if sotto:
                    out.append((sotto, imp["riga"], imp["pigro"], [(alias or nome, None)]))
                elif modulo:
                    out.append((modulo, imp["riga"], imp["pigro"], [(alias or nome, nome)] if nome != "*" else []))
            continue
        if not imp["modulo"]:
            continue
        modulo = _assoluto(moduli, imp["modulo"], p)
        for nome, alias in imp["nomi"]:
            sotto = _assoluto(moduli, f"{imp['modulo']}.{nome}", p) if nome != "*" else None
            if sotto:
                out.append((sotto, imp["riga"], imp["pigro"], [(alias or nome, None)]))
            elif modulo:
                out.append((modulo, imp["riga"], imp["pigro"], [(alias or nome, nome)] if nome != "*" else []))
    return out


def _risolvi_js(p: str, spec: str, esistenti: set[str]) -> str | None:
    if spec not in (".", "..") and not spec.startswith(("./", "../")):
        return None                                   # pacchetti e alias: fuori dalla repo per noi
    base = posixpath.normpath(posixpath.join(_dir(p), spec))
    if base == ".." or base.startswith("../"):
        return None
    if base == ".":
        base = ""
    pref = f"{base}/" if base else ""
    prove = ([base, *(base + e for e in _EST_JS)] if base else []) + [f"{pref}index{e}" for e in _EST_JS]
    if base.endswith(".js"):                          # ESM in TypeScript: «./x.js» è x.ts
        prove += [base[:-3] + e for e in (".ts", ".tsx")]
    elif base.endswith(".jsx"):
        prove.append(base[:-4] + ".tsx")
    return next((c for c in prove if c in esistenti and c != p), None)


def analizza_file(p: str, testo: str) -> tuple[dict, dict]:
    """(nodo, dati interni) di un file sorgente, dal solo suo testo: si chiama un file alla volta
    mentre si legge la cartella, così il grafo si costruisce senza tenere in memoria tutti i testi.
    Nei dati interni anche `caratteri` e `a_capo` (per stimare lo spazio senza rileggere il file) e,
    per JS/TS, le righe d'uso dei nomi importati (`usi_import`)."""
    nome = PurePosixPath(p).name
    nodo = {"percorso": p, "linguaggio": linguaggio_di(p), "righe": len(testo.splitlines()),
            "byte": len(testo.encode("utf-8")), "test": e_test(p), "entrypoint": False,
            "classi": [], "funzioni": [], "funzioni_problematiche": [], "except_nudi": [], "default_mutabili": [],
            "todo": len(_TODO.findall(testo)), "errore_sintassi": False}
    if p.endswith((".py", ".pyi")):
        info = analizza_python(testo)
        for k in ("classi", "funzioni", "funzioni_problematiche", "except_nudi", "default_mutabili",
                  "errore_sintassi"):
            nodo[k] = info[k]
    elif p.endswith(_EST_JS):
        info = analizza_js(testo)
        nodo["funzioni"] = info["esportati"]
    else:
        info = {"firme": [], "simboli": set(), "import": []}
    # Script Python con `if __name__ == "__main__":` e script JS senza export (caricati da una
    # pagina HTML con <script>): punti d'ingresso, non orfani.
    script_pagina = p.endswith(_EST_JS) and not info.get("esportati") and not re.search(r"\bmodule\.exports\b", testo)
    nodo["entrypoint"] = nome in PUNTI_INGRESSO or bool(info.get("script")) or script_pagina
    info["caratteri"], info["a_capo"] = len(testo), testo.count("\n")
    if p.endswith(_EST_JS):
        testo_senza_import = _JS_IMPORT.sub("", testo)
        info["usi_import"] = [
            {locale: righe for locale in imp["locali"]
             if (righe := [_riga_di(testo_senza_import, m.start()) for m in
                           re.finditer(rf"(?<![\w$.]){re.escape(locale)}\b", testo_senza_import)])}
            for imp in info["import"]]
    return nodo, info


def costruisci(file, tutti: set[str] | None = None, *, analisi: dict | None = None) -> Grafo:
    """Il grafo dei file sorgente in `file` (percorso relativo con «/» → testo). `tutti`: tutti i
    percorsi visti nella cartella (anche non letti), per riconoscere i pacchetti (__init__.py).

    `analisi` (facoltativo): {percorso: analizza_file(...)} già calcolata leggendo un file alla
    volta; allora `file` serve solo come `g.testi` e può essere una mappa che rilegge dal disco
    (Analisi repo), da cui si prendono soltanto i testi che servono davvero."""
    if analisi is None:
        analisi = {p: analizza_file(p, file[p]) for p in sorted(p for p in file if e_sorgente(p))}
    percorsi = sorted(p for p in analisi if e_sorgente(p))
    esistenti = set(percorsi)
    tutti = set(tutti or ()) | esistenti
    nodi = {p: analisi[p][0] for p in percorsi}
    interni = {p: analisi[p][1] for p in percorsi}

    # archi importa / chiama
    moduli = _mappa_moduli(percorsi, tutti)
    importa: dict[tuple, dict] = {}
    chiama: dict[tuple, dict] = {}
    for p in percorsi:
        info = interni[p]
        if p.endswith((".py", ".pyi")) and not info.get("errore_sintassi"):
            legami_mod, legami_sim = {}, {}
            for dest, riga, pigro, legami in _risolvi_python(p, info, moduli, esistenti):
                if dest == p:
                    continue
                a = importa.setdefault((p, dest), {"da": p, "a": dest, "tipo": "importa", "righe": [], "pigro": True})
                if riga not in a["righe"]:
                    a["righe"].append(riga)
                a["pigro"] = a["pigro"] and pigro
                for locale, simbolo in legami:
                    (legami_mod if simbolo is None else legami_sim)[locale] = (dest, simbolo)
            usi: dict[tuple, dict] = {}
            for locale, (dest, simbolo) in legami_sim.items():
                righe = info["usi"].get(locale, [])
                if righe:
                    usi.setdefault((p, dest), {}).setdefault(simbolo, []).extend(righe)
            for catena_usata, righe in info["usi_attr"].items():
                parti = catena_usata.split(".")
                for k in range(len(parti) - 1, 0, -1):
                    base = ".".join(parti[:k])
                    if base in legami_mod:
                        dest = legami_mod[base][0]
                        if parti[k] in interni[dest].get("simboli", ()):
                            usi.setdefault((p, dest), {}).setdefault(parti[k], []).extend(righe)
                        break
            for (da, a), simboli in usi.items():
                if da == a:
                    continue
                chiama[(da, a)] = {"da": da, "a": a, "tipo": "chiama", "simboli": sorted(simboli),
                                   "riferimenti": sum(len(v) for v in simboli.values()),
                                   "righe": sorted({r for v in simboli.values() for r in v})[:MAX_RIGHE_USO]}
        elif p.endswith(_EST_JS):
            for imp, usati in zip(info["import"], info.get("usi_import") or [{}] * len(info["import"])):
                dest = _risolvi_js(p, imp["da"], esistenti)
                if not dest:
                    continue
                a = importa.setdefault((p, dest), {"da": p, "a": dest, "tipo": "importa", "righe": [], "pigro": True})
                if imp["riga"] not in a["righe"]:
                    a["righe"].append(imp["riga"])
                a["pigro"] = a["pigro"] and bool(imp.get("pigro"))
                if usati:
                    c = chiama.setdefault((p, dest), {"da": p, "a": dest, "tipo": "chiama", "simboli": [],
                                                      "riferimenti": 0, "righe": []})
                    c["simboli"] = sorted(set(c["simboli"]) | set(usati))
                    c["riferimenti"] += sum(len(v) for v in usati.values())
                    c["righe"] = []                    # righe del file senza import: non affidabili

    # archi testa
    testa: dict[tuple, dict] = {}
    for (da, a), arco in importa.items():
        if nodi[da]["test"] and not nodi[a]["test"]:
            testa[(da, a)] = {"da": da, "a": a, "tipo": "testa", "motivo": "import"}
    per_nome: dict[str, list[str]] = {}
    for p in percorsi:
        if nodi[p]["test"]:
            continue
        stem = PurePosixPath(p).stem
        if stem == "__init__":
            stem = PurePosixPath(p).parent.name
        per_nome.setdefault(stem, []).append(p)
    for p in percorsi:
        if not nodi[p]["test"]:
            continue
        base = nome_base_test(p)
        dest = _scegli(per_nome.get(base or "", []), p)
        if dest and (p, dest) not in testa:
            testa[(p, dest)] = {"da": p, "a": dest, "tipo": "testa", "motivo": "nome"}

    archi = ([{**v, "righe": sorted(v["righe"])} for _, v in sorted(importa.items())] +
             [v for _, v in sorted(chiama.items())] + [v for _, v in sorted(testa.items())])
    testi = file.ristretta(percorsi) if hasattr(file, "ristretta") else {p: file[p] for p in percorsi}
    g = Grafo(nodi, archi, {}, testi=testi, interni=interni)
    _analizza(g)
    return g


# ---------- analisi strutturale ----------

def pagerank(nodi: list[str], archi: list[tuple[str, str]], giri: int = 100) -> dict[str, float]:
    """PageRank deterministico (ordine fisso, nodi senza uscite redistribuiti a tutti)."""
    n = len(nodi)
    if not n:
        return {}
    uscenti = {v: [] for v in nodi}
    for a, b in sorted(set(archi)):
        if a in uscenti and b in uscenti and a != b:
            uscenti[a].append(b)
    pr = {v: 1.0 / n for v in nodi}
    for _ in range(giri):
        pozzi = sum(pr[v] for v in nodi if not uscenti[v])
        nuovo = {v: (1 - SMORZAMENTO) / n + SMORZAMENTO * pozzi / n for v in nodi}
        for v in nodi:
            if uscenti[v]:
                quota = SMORZAMENTO * pr[v] / len(uscenti[v])
                for w in uscenti[v]:
                    nuovo[w] += quota
        scarto = sum(abs(nuovo[v] - pr[v]) for v in nodi)
        pr = nuovo
        if scarto < 1e-12:
            break
    return pr


def componenti_forti(nodi: list[str], archi: list[tuple[str, str]]) -> list[list[str]]:
    """Tarjan iterativo (una DFS deterministica): le componenti fortemente connesse, ordinate."""
    adiacenti = {v: [] for v in nodi}
    for a, b in sorted(set(archi)):
        if a in adiacenti and b in adiacenti:
            adiacenti[a].append(b)
    indice, basso, in_pila, pila, out, contatore = {}, {}, set(), [], [], 0
    for radice in sorted(nodi):
        if radice in indice:
            continue
        lavoro = [(radice, 0)]
        while lavoro:
            v, i = lavoro.pop()
            if i == 0:
                indice[v] = basso[v] = contatore
                contatore += 1
                pila.append(v)
                in_pila.add(v)
            ricorsione = False
            for j in range(i, len(adiacenti[v])):
                w = adiacenti[v][j]
                if w not in indice:
                    lavoro.append((v, j + 1))
                    lavoro.append((w, 0))
                    ricorsione = True
                    break
                if w in in_pila:
                    basso[v] = min(basso[v], indice[w])
            if ricorsione:
                continue
            if basso[v] == indice[v]:
                comp = []
                while True:
                    w = pila.pop()
                    in_pila.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                out.append(sorted(comp))
            if lavoro:
                padre = lavoro[-1][0]
                basso[padre] = min(basso[padre], basso[v])
    return sorted(out)


def cicli(nodi: list[str], archi: list[tuple[str, str]]) -> list[list[str]]:
    """Per ogni componente con più di un file, il ciclo più corto che parte dal file minore:
    [A, B, …, A]. Al massimo MAX_CICLI."""
    adiacenti: dict[str, list[str]] = {}
    for a, b in sorted(set(archi)):
        adiacenti.setdefault(a, []).append(b)
    out = []
    for comp in componenti_forti(nodi, archi):
        if len(comp) < 2:
            continue
        dentro, inizio = set(comp), comp[0]
        padre, coda, trovato = {inizio: None}, [inizio], None
        while coda and trovato is None:
            v = coda.pop(0)
            for w in adiacenti.get(v, []):
                if w == inizio:
                    trovato = v
                    break
                if w in dentro and w not in padre:
                    padre[w] = v
                    coda.append(w)
        if trovato is None:
            continue
        cammino = [trovato]
        while padre[cammino[-1]] is not None:
            cammino.append(padre[cammino[-1]])
        out.append(list(reversed(cammino)) + [inizio])
        if len(out) >= MAX_CICLI:
            break
    return out


def _analizza(g: Grafo) -> None:
    non_test = sorted(p for p, n in g.nodi.items() if not n["test"])
    imp = [(a["da"], a["a"]) for a in g.archi_di("importa")]
    imp_prod = [(a, b) for a, b in imp if not g.nodi[a]["test"] and not g.nodi[b]["test"]]
    pr = pagerank(non_test, imp_prod)
    massimo = max(pr.values(), default=0) or 1
    for p, n in g.nodi.items():
        n["fan_in"] = len({a for a, b in imp_prod if b == p})
        n["fan_out"] = len({b for a, b in imp_prod if a == p})
        n["fan_in_test"] = len({a for a, b in imp if b == p and g.nodi[a]["test"]})
        n["pagerank"] = round(pr.get(p, 0.0), 6)
        n["centralita"] = round(pr.get(p, 0.0) / massimo, 4) if p in pr else 0.0
        n["testato_da"] = sorted(a["da"] for a in g.archi_di("testa") if a["a"] == p)
        n["complessita_max"] = max((f["complessita"] for f in n["funzioni_problematiche"]), default=0)
    non_pigri = [(a["da"], a["a"]) for a in g.archi_di("importa") if not a.get("pigro")]
    cic = cicli(sorted(g.nodi), non_pigri)
    monoliti, snodi, orfani = [], [], []
    ha_test = any(n["test"] for n in g.nodi.values())
    entranti = {a["a"] for a in g.archi}
    for p in sorted(g.nodi):
        n = g.nodi[p]
        accoppiamento = n["fan_in"] + n["fan_out"]
        if not n["test"]:
            motivi = []
            if n["righe"] >= MONOLITE_RIGHE:
                motivi.append(f"{n['righe']} righe")
            elif n["righe"] >= MONOLITE_RIGHE_ACCOPPIATO and accoppiamento >= MONOLITE_ACCOPPIAMENTO:
                motivi.append(f"{n['righe']} righe e {accoppiamento} collegamenti")
            if accoppiamento >= ALTO_ACCOPPIAMENTO:
                motivi.append(f"alto accoppiamento (in {n['fan_in']}, out {n['fan_out']})")
            if motivi:
                monoliti.append({"percorso": p, "motivi": motivi})
            if ha_test:
                critico = []
                if n["fan_in"] >= SNODO_FAN_IN:
                    critico.append(f"usato da {n['fan_in']} file")
                if n["complessita_max"] >= SNODO_COMPLESSITA:
                    critico.append(f"complessità fino a {n['complessita_max']}")
                elif len(n["funzioni_problematiche"]) >= 2:
                    critico.append(f"{len(n['funzioni_problematiche'])} funzioni lunghe o complesse")
                if critico and not n["testato_da"] and PurePosixPath(p).name != "__init__.py":
                    snodi.append({"percorso": p, "motivi": critico})
            risolvibile = n["linguaggio"] in ("python", "javascript", "typescript")
            if risolvibile and p not in entranti and not n["entrypoint"]:
                orfani.append(p)
    g.analisi = {"cicli": cic, "monoliti": monoliti, "snodi_senza_test": snodi, "test_nel_percorso": ha_test,
                 "orfani": orfani, "centrali": [p for p in sorted(pr, key=lambda x: (-pr[x], x))][:10] if pr else []}


# ---------- priorità e selezione del contesto ----------

def punteggi(g: Grafo, sicurezza: dict[str, dict] | None = None) -> dict[str, float]:
    """Priorità di lettura: centralità (PageRank), fan-in, complessità e finding di sicurezza.
    I test valgono un terzo: servono, ma raramente sono il cuore dell'architettura."""
    sicurezza = sicurezza or {}
    pesi_sic = {"critica": 10, "alta": 5, "media": 2, "bassa": 1}
    sic = {p: sum(pesi_sic.get(k, 0) * v for k, v in (sicurezza.get(p) or {}).items()) for p in g.nodi}
    max_in = max((n["fan_in"] for n in g.nodi.values()), default=0) or 1
    max_c = max((n["complessita_max"] + len(n["funzioni_problematiche"]) for n in g.nodi.values()), default=0) or 1
    max_s = max(sic.values(), default=0) or 1
    out = {}
    for p, n in g.nodi.items():
        v = (0.45 * n["centralita"] + 0.20 * n["fan_in"] / max_in +
             0.15 * (n["complessita_max"] + len(n["funzioni_problematiche"])) / max_c + 0.20 * sic[p] / max_s)
        out[p] = round(v * (0.3 if n["test"] else 1.0), 6)
    return out


def ordine_priorita(g: Grafo, punti: dict[str, float]) -> list[str]:
    return sorted(g.nodi, key=lambda p: (-punti.get(p, 0), p))


_PAROLA = re.compile(r"[A-Za-z_][\w]*")
_SIMBOLO_BACKTICK = re.compile(r"`(?:[A-Za-z_]\w*\.)*([A-Za-z_]\w*)(?:\(\))?`")
_SIMBOLO_CHIAMATA = re.compile(r"(?<!\w)([A-Za-z_]\w*)\(\)")
_PAROLE_GENERICHE_FOCUS = frozenset({
    "repo", "repository", "codice", "code", "test", "tests", "file", "files", "progetto", "project",
    "plugin", "plugins", "server", "app", "main", "index", "util", "utils", "config", "modulo", "moduli",
    "script", "data",
    "analizza", "analisi", "sicurezza", "architettura", "struttura", "strutturali", "rapporto",
    "migliorie", "miglioramenti", "critici", "critico", "punti", "proponi", "controllo", "verifica",
    "errore", "errori", "modifiche", "modifica", "contesto", "stato", "lista", "guida",
})


def trova_focus(g: Grafo, richiesta: str, massimo: int = 3) -> list[str]:
    """I file su cui verte la richiesta: per percorso o nome di file esatto, poi per simbolo
    (solo snake_case, CamelCase o citato con backtick/`()`) e infine per nome del modulo senza
    estensione (parole di almeno 4 lettere, escluse le parole generiche)."""
    t = richiesta or ""
    trovati: list[str] = []

    def aggiungi(p):
        if p not in trovati:
            trovati.append(p)
    citati = re.findall(r"[\w./\\-]+\.\w{1,5}\b", t)
    for c in citati:
        c = c.replace("\\", "/").lstrip("./")
        esatti = [p for p in sorted(g.nodi) if p == c or p.endswith("/" + c)] or \
            [p for p in sorted(g.nodi) if c.endswith("/" + p)]          # «src/verice/x.py» con PATH: src/verice
        for p in esatti[:massimo]:
            aggiungi(p)
    if not trovati:
        simboli_espliciti = {s for s in (*_SIMBOLO_BACKTICK.findall(t), *_SIMBOLO_CHIAMATA.findall(t)) if len(s) >= 2}
        simboli_strutturali = {
            w for w in _PAROLA.findall(t)
            if len(w) >= 4 and w.lower() not in _PAROLE_GENERICHE_FOCUS
            and ("_" in w or (any(c.isupper() for c in w) and any(c.islower() for c in w)))
        }
        for p in sorted(g.nodi):
            n = g.nodi[p]
            definiti = set(n["funzioni"] + n["classi"])
            if (simboli_espliciti & definiti) or (simboli_strutturali & {s for s in definiti if len(s) >= 4}):
                aggiungi(p)
    if not trovati:
        parole_min = {w.lower() for w in _PAROLA.findall(t) if len(w) >= 4} - _PAROLE_GENERICHE_FOCUS
        for p in sorted(g.nodi):
            stem = PurePosixPath(p).stem.lower()
            if stem == "__init__":
                stem = PurePosixPath(p).parent.name.lower()
            if stem in parole_min and not g.nodi[p]["test"]:
                aggiungi(p)
    if len(trovati) > massimo:                   # troppi candidati (simbolo comune): prima i più centrali
        trovati.sort(key=lambda p: (-g.nodi[p]["centralita"], p))
    return trovati[:massimo]


def righe_numerate(testo: str, maschera=None, da: int = 1, a: int | None = None) -> str:
    """Le righe [da, a] numerate «  12: codice», con i segreti nascosti (prima di tagliare, come
    motore_scan.contesto) e i delimitatori «<<<»/«>>>» neutralizzati."""
    tutte = testo.splitlines()
    a = len(tutte) if a is None else min(a, len(tutte))
    finestra = tutte[da - 1:a]
    if maschera:
        mascherate = maschera("\n".join(finestra)).split("\n")
        finestra = mascherate if len(mascherate) == len(finestra) else [maschera(r) for r in finestra]
    out = []
    for n, r in zip(range(da, a + 1), finestra):
        r = MS.neutralizza(r if len(r) <= MAX_RIGA_CONTESTO else r[:MAX_RIGA_CONTESTO] + "…")
        out.append(f"{n:>4}: {r}")
    return "\n".join(out)


def blocco_file(percorso: str, corpo: str, descrizione: str) -> str:
    p = MS.neutralizza(percorso)
    return f"<<<FILE {p} · {descrizione}>>>\n{corpo}\n<<<FINE FILE {p}>>>"


def firme_di(g: Grafo, p: str, maschera=None) -> str:
    info = g.interni.get(p, {})
    righe = []
    for f in info.get("firme", []):
        firma = maschera(f["firma"]) if maschera else f["firma"]
        if len(firma) > 120:
            firma = firma[:119] + "…"
        righe.append(f"  riga {f['riga']}: {MS.neutralizza(firma)}")
    if not righe:
        righe = ["  (nessuna funzione o classe di primo livello)"]
    return f"<<<FIRME {MS.neutralizza(p)} · {g.nodi[p]['righe']} righe>>>\n" + "\n".join(righe[:40]) + \
        (f"\n  … altre {len(righe) - 40}" if len(righe) > 40 else "") + "\n<<<FINE FIRME>>>"


def _intorno(g: Grafo, chiamante: str, focus: list[str], maschera, raggio: int = 3) -> str | None:
    """Le righe del chiamante attorno agli usi dei simboli dei file in focus (±raggio), numerate."""
    righe = sorted({r for a in g.archi if a["tipo"] == "chiama" and a["da"] == chiamante and a["a"] in focus
                    for r in a.get("righe", [])} |
                   {r for a in g.archi if a["tipo"] == "importa" and a["da"] == chiamante and a["a"] in focus
                    for r in a["righe"]})
    if not righe:
        return None
    totale = g.nodi[chiamante]["righe"]
    finestre: list[list[int]] = []
    for r in righe:
        a, b = max(1, r - raggio), min(totale, r + raggio)
        if finestre and a <= finestre[-1][1] + 1:
            finestre[-1][1] = max(finestre[-1][1], b)
        else:
            finestre.append([a, b])
    pezzi = [righe_numerate(g.testi[chiamante], maschera, a, b) for a, b in finestre]
    return "\n   …\n".join(pezzi)


def mappa(g: Grafo, punti: dict[str, float], budget: int, sicurezza: dict[str, dict] | None = None,
          maschera=None) -> str:
    """La mappa compatta: conteggi, anomalie, relazioni principali e l'albero dei file con le firme
    dei file più importanti, ridotta finché sta in `budget` caratteri."""
    if budget <= 0:
        return ""
    sicurezza = sicurezza or {}
    conti = {t: len(g.archi_di(t)) for t in ("importa", "chiama", "testa")}
    testa = [f"MAPPA DEL GRAFO: {len(g.nodi)} file sorgente; archi importa {conti['importa']}, "
             f"chiama {conti['chiama']}, testa {conti['testa']}."]
    an = g.analisi
    if g.nodi and not an.get("test_nel_percorso", True):
        testa.append("NOTA TEST: nessun file di test trovato dentro questa cartella; i test potrebbero "
                     "risiedere in una directory separata (es. tests/).")
    anomalie = []
    for c in an["cicli"][:8]:
        anomalie.append("ciclo di import: " + " → ".join(c))
    for m in an["monoliti"][:8]:
        anomalie.append(f"monolite: {m['percorso']} ({'; '.join(m['motivi'])})")
    for s in an["snodi_senza_test"][:8]:
        anomalie.append(f"snodo senza test: {s['percorso']} ({'; '.join(s['motivi'])})")
    if an["orfani"]:
        anomalie.append(f"potenzialmente orfani ({len(an['orfani'])}): " + ", ".join(an["orfani"][:12])
                        + (" …" if len(an["orfani"]) > 12 else ""))
    blocco_anomalie = ["ANOMALIE STRUTTURALI (deterministiche):", *(f"- {MS.neutralizza(a)}" for a in anomalie)] if anomalie else \
        ["ANOMALIE STRUTTURALI: nessuna rilevata."]
    relazioni = sorted(g.archi_di("importa"), key=lambda a: (-(punti.get(a["a"], 0) + punti.get(a["da"], 0)), a["da"], a["a"]))
    chiamate = {(a["da"], a["a"]): a for a in g.archi_di("chiama")}
    blocco_rel = ["RELAZIONI PRINCIPALI (A → B: A importa B; fra parentesi i simboli usati):"]
    for a in relazioni[:25]:
        c = chiamate.get((a["da"], a["a"]))
        blocco_rel.append(MS.neutralizza(f"- {a['da']} → {a['a']}" + (f" ({', '.join(c['simboli'][:6])})" if c else "")
                                         + (" [import dentro una funzione]" if a.get("pigro") else "")))
    ordine = ordine_priorita(g, punti)

    def albero(con_firme: set[str], inclusi: list[str]) -> list[str]:
        out = ["FILE (percorso · righe · usato da / usa · ★ importanza · sicurezza · firme):"]
        for p in sorted(inclusi):
            n = g.nodi[p]
            s = sicurezza.get(p) or {}
            sic = ",".join(f"{k} {v}" for k, v in s.items() if v)
            riga = (f"- {p} · {n['righe']} r · in {n['fan_in']}/out {n['fan_out']} · ★{punti.get(p, 0):.2f}"
                    + (" · test" if n["test"] else "") + (f" · sicurezza: {sic}" if sic else ""))
            if p in con_firme:
                firme = []
                for f in g.interni.get(p, {}).get("firme", [])[:8]:
                    fm = maschera(f["firma"]) if maschera else f["firma"]
                    firme.append(fm[:120] + "…" if len(fm) > 120 else fm)
                if firme:
                    riga += " · " + "; ".join(firme)
            out.append(MS.neutralizza(riga))
        if len(inclusi) < len(g.nodi):
            out.append(f"- … e altri {len(g.nodi) - len(inclusi)} file meno importanti (elenco completo in grafo_repo.json)")
        return out
    k = min(30, len(ordine))
    inclusi = list(ordine)
    while True:
        testo = "\n".join([*testa, "", *blocco_anomalie, "", *blocco_rel, "", *albero(set(ordine[:k]), inclusi)])
        if len(testo) <= budget:
            return testo
        if k > 0:
            k //= 2
        elif len(inclusi) > 5:
            inclusi = inclusi[:max(5, int(len(inclusi) * 0.7))]
        elif len(blocco_rel) > 6:
            blocco_rel = blocco_rel[:6]
        else:
            return testo[:budget]


@dataclass
class Selezione:
    modalita: str                      # "panoramica" | "mirata"
    focus: list
    testo: str                         # mappa + blocchi, pronto per il modello
    interi: list = field(default_factory=list)
    parziali: list = field(default_factory=list)      # [{"percorso", "righe": "1-80"}]
    intorno: list = field(default_factory=list)       # chiamanti mostrati solo attorno agli usi
    firme: list = field(default_factory=list)
    esclusi: list = field(default_factory=list)
    budget: int = 0
    usati: int = 0

    def a_dict(self) -> dict:
        return {"modalita": self.modalita, "focus": self.focus, "interi": self.interi, "parziali": self.parziali,
                "intorno": self.intorno, "solo_firme": self.firme, "esclusi_per_budget": self.esclusi,
                "budget_caratteri": self.budget, "usati_caratteri": self.usati}


QUOTA_MAPPA_PANORAMICA = 0.35
QUOTA_MAPPA_MIRATA = 0.15
MIN_PARZIALE = 1500                   # sotto questo spazio un file non si manda neanche a pezzi
QUOTA_FOCUS = 0.6                     # parte del budget (dopo la mappa) per i file in focus
QUOTA_FILE_PANORAMICA = 0.3           # parte del budget per un solo file in panoramica


def _righe_preparate(testo: str, maschera=None) -> list[str]:
    """Tutte le righe del file mascherate una sola volta, troncate, neutralizzate e numerate."""
    tutte = testo.split("\n")
    if tutte and tutte[-1] == "":
        tutte.pop()
    if not tutte:
        return []
    if maschera:
        mascherate = maschera("\n".join(tutte)).split("\n")
        tutte = mascherate if len(mascherate) == len(tutte) else [maschera(r) for r in tutte]
    out = []
    for n, r in enumerate(tutte, 1):
        r = MS.neutralizza(r if len(r) <= MAX_RIGA_CONTESTO else r[:MAX_RIGA_CONTESTO] + "…")
        out.append(f"{n:>4}: {r}")
    return out


def _riga_bersaglio(g: Grafo, p: str, richiesta: str) -> int | None:
    t = richiesta or ""
    nome = PurePosixPath(p).name
    if m := re.search(rf"(?<![\w./\\]){re.escape(nome)}:(\d+)\b", t, re.I):
        return int(m[1])
    righe_simboli = g.interni.get(p, {}).get("righe_simboli", {})
    if righe_simboli:
        parole = set(_PAROLA.findall(t))
        candidati = [s for s in parole if s in righe_simboli]
        if candidati:
            scelto = max(candidati, key=lambda s: (len(s), -righe_simboli[s]))
            return righe_simboli[scelto]
    if m := re.search(r"\b(?:riga|linea|line)\s+(\d+)\b", t, re.I):
        return int(m[1])
    return None


def seleziona_contesto(g: Grafo, richiesta: str, budget: int, *, punti: dict[str, float] | None = None,
                       sicurezza: dict[str, dict] | None = None, maschera=None,
                       focus: list[str] | None = None) -> Selezione:
    """Il contesto per il modello dentro `budget` caratteri (vedi il docstring del modulo).
    `maschera`: la funzione che nasconde i segreti (motore_scan.Libreria.maschera)."""
    punti = punti if punti is not None else punteggi(g, sicurezza)
    focus = [p for p in (focus if focus is not None else trova_focus(g, richiesta)) if p in g.nodi]
    modalita = "mirata" if focus else "panoramica"
    quota = QUOTA_MAPPA_MIRATA if focus else QUOTA_MAPPA_PANORAMICA
    budget_mappa = min(budget, max(800, int(budget * quota))) if budget > 0 else 0
    testo_mappa = mappa(g, punti, budget_mappa, sicurezza, maschera=maschera)
    sel = Selezione(modalita, focus, "", budget=budget)
    blocchi: list[str] = [testo_mappa] if testo_mappa else []
    restano = max(0, budget - len(testo_mappa))
    messi: dict[str, str] = {}              # percorso → forma usata
    cache_righe: dict[str, list[str]] = {}
    cache_interi: dict[str, str] = {}

    def righe_di(p: str) -> list[str]:
        if p not in cache_righe:
            cache_righe[p] = _righe_preparate(g.testi[p], maschera)
        return cache_righe[p]

    def intero(p) -> str:
        if p not in cache_interi:
            righe = righe_di(p)
            cache_interi[p] = blocco_file(p, "\n".join(righe), f"intero · {g.nodi[p]['righe']} righe")
        return cache_interi[p]

    def prova(p, forma) -> bool:
        nonlocal restano
        if forma == "intero":
            b = intero(p)
        elif forma == "firme":
            b = firme_di(g, p, maschera=maschera)
        elif forma == "intorno":
            corpo = _intorno(g, p, focus, maschera)
            if corpo is None:
                return False
            b = blocco_file(p, corpo, f"solo le righe attorno agli usi dei file in focus · {g.nodi[p]['righe']} righe")
        else:
            raise ValueError(forma)
        if len(b) + 2 > restano:
            return False
        blocchi.append(b)
        restano -= len(b) + 2
        messi[p] = forma
        return True

    def parziale(p, quota: int | None = None, centro: int | None = None) -> bool:
        nonlocal restano
        spazio = min(restano, quota) if quota is not None else restano
        if spazio < MIN_PARZIALE:
            return False
        righe = righe_di(p)
        totale = len(righe)
        if not totale:
            return False
        intestazione_max = blocco_file(p, "", f"PARZIALE · righe {totale}-{totale} di {totale}")
        disponibile = spazio - 2 - len(intestazione_max)
        if disponibile <= 0:
            return False
        if centro is not None and 1 <= centro <= totale:
            lo = max(0, (centro - 1) - 15)
            hi, usato = lo, 0
            while hi < totale:
                costo = len(righe[hi]) + (1 if hi > lo else 0)
                if usato + costo > disponibile:
                    break
                usato += costo
                hi += 1
            while lo > 0:
                costo = len(righe[lo - 1]) + (1 if hi > lo else 0)
                if usato + costo > disponibile:
                    break
                lo -= 1
                usato += costo
        else:
            lo, hi, usato = 0, 0, 0
            while hi < totale:
                costo = len(righe[hi]) + (1 if hi > lo else 0)
                if usato + costo > disponibile:
                    break
                usato += costo
                hi += 1
        if hi - lo < 20:
            return False
        b = blocco_file(p, "\n".join(righe[lo:hi]), f"PARZIALE · righe {lo + 1}-{hi} di {totale}")
        if len(b) + 2 > spazio:
            return False
        blocchi.append(b)
        restano -= len(b) + 2
        messi[p] = "parziale"
        sel.parziali.append({"percorso": p, "righe": f"{lo + 1}-{hi}", "totale": totale})
        return True

    if focus:
        # Un file in focus troppo grande non deve lasciare senza spazio chiamanti, test e importati:
        # al più QUOTA_FOCUS del budget per i file in focus, con le firme complete in testa.
        quota_focus = int(restano * QUOTA_FOCUS / len(focus))
        for p in focus:
            if len(intero(p)) + 2 <= min(restano, quota_focus) and prova(p, "intero"):
                continue
            prima_firme = restano
            prova(p, "firme")
            usati_firme = prima_firme - restano
            parziale(p, max(0, quota_focus - usati_firme), centro=_riga_bersaglio(g, p, richiesta))
        chiamanti = [x for x in sorted({c for f in focus for c in g.entranti(f)}, key=lambda x: (-punti.get(x, 0), x))
                     if x not in focus and not g.nodi[x]["test"]]
        importati = [x for x in sorted({c for f in focus for c in g.uscenti(f)}, key=lambda x: (-punti.get(x, 0), x))
                     if x not in focus and x not in chiamanti]
        test = [x for x in sorted({c for f in focus for c in g.entranti(f, ("testa",))}) if x not in focus]
        # 1) copertura: ogni vicino almeno in forma compatta
        for p in chiamanti:
            prova(p, "intorno") or prova(p, "firme")
        for p in test + importati:
            if p not in messi:
                prova(p, "firme")
        # 2) profondità: chiamanti, test e importati per intero, se c'è spazio
        for p in chiamanti + test + importati:
            if messi.get(p) in ("intorno", "firme"):
                vecchio = next(i for i, b in enumerate(blocchi) if b.startswith((f"<<<FILE {MS.neutralizza(p)} ·",
                                                                                  f"<<<FIRME {MS.neutralizza(p)} ·")))
                liberato = len(blocchi[vecchio]) + 2
                b = intero(p)
                if len(b) + 2 <= restano + liberato:
                    blocchi[vecchio] = b
                    restano += liberato - len(b) - 2
                    messi[p] = "intero"
        # 3) secondo salto: firme dei chiamanti dei chiamanti e degli importati degli importati
        secondo = sorted({c for x in chiamanti for c in g.entranti(x)} | {c for x in importati for c in g.uscenti(x)},
                         key=lambda x: (-punti.get(x, 0), x))
        for p in secondo:
            if p not in messi and p not in focus:
                prova(p, "firme")
    else:
        # Per importanza: interi se stanno nella quota per file (così entrano più file cardine invece
        # di uno solo enorme); i più grandi entrano con le firme complete e l'inizio, nella stessa quota.
        quota_file = max(MIN_PARZIALE, int(restano * QUOTA_FILE_PANORAMICA))
        for p in ordine_priorita(g, punti):
            if restano < 400:
                break
            # stima per eccesso (numero di riga e delimitatori) prima di mascherare e numerare davvero
            caratteri = g.interni.get(p, {}).get("caratteri")
            stima = (len(g.testi[p]) if caratteri is None else caratteri) + 8 * (g.nodi[p]["righe"] + 1) + 160
            if stima <= quota_file * 1.1 and len(intero(p)) + 2 <= quota_file:
                prova(p, "intero")
            elif restano >= MIN_PARZIALE + 600:
                prima_firme = restano
                prova(p, "firme")
                usati_firme = prima_firme - restano
                parziale(p, max(0, quota_file - usati_firme))
    for p, forma in messi.items():
        {"intero": sel.interi, "intorno": sel.intorno, "firme": sel.firme}.get(forma, []).append(p)
    sel.esclusi = sorted(p for p in g.nodi if p not in messi)
    sel.testo = "\n\n".join(blocchi)
    sel.usati = len(sel.testo)
    return sel
