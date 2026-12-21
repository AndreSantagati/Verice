"""
Sandbox del Programmatore: esegue i test del codice generato in un container Docker isolato.

Vincoli del container: niente rete, root in sola lettura, nessuna capability, utente non
root, limiti di memoria, processi e CPU. Usa l'immagine nativa dell'host (arm64 su Apple
Silicon, amd64 su x86_64), così non gira in emulazione, e passa i file via stdin in un tmpfs
invece di montarli: nulla del filesystem dell'host entra nel container.

Un container per esecuzione, rimosso alla fine anche in caso di timeout. `--pull never`:
nessun download implicito; l'immagine si scarica una volta a mano (`docker pull IMMAGINE`).
"""
import json
import math
import os
import platform
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path, PurePosixPath, PureWindowsPath

# python:3.12-slim, digest dell'indice multi-architettura (9 novembre 2026): risolve da sé
# arm64 su Apple Silicon e amd64 su x86_64.
IMMAGINE = "python@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b"


def piattaforma_nativa(machine: str | None = None) -> str:
    """La piattaforma Docker nativa dell'host (evita l'emulazione QEMU)."""
    arch = (machine if machine is not None else platform.machine()).lower()
    if arch in ("arm64", "aarch64"):
        return "linux/arm64"
    return "linux/amd64"


PIATTAFORMA = piattaforma_nativa()
ETICHETTA = "verice.sandbox"
MARCATORE = "@@ESITO_VERICE@@"
MARCATORE_EVENTO = "@@EVENTO_VERICE@@"

# Gira dentro il container: scrive i file in workdir, esegue i test unittest indicati, stampa
# una riga per ogni test (start/done), con un watchdog faulthandler che nomina il test bloccato
# e il suo stack, e stampa il riepilogo finale dopo il marcatore.
AVVIO = r"""
import faulthandler, io, json, os, sys, unittest
dati = json.load(sys.stdin)
workdir = dati.get("workdir") or "/work"
per_test_timeout = float(dati.get("per_test_timeout") or 0.0)
for rel, testo in dati["file"].items():
    p = os.path.join(workdir, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(testo)
sys.path.insert(0, workdir)
os.chdir(workdir)
esiti = {}
def _emit(ev):
    sys.stdout.write("@@EVENTO@@" + json.dumps(ev, ensure_ascii=False) + "\n")
    sys.stdout.flush()
class R(unittest.TextTestResult):
    def startTest(self, t):
        super().startTest(t)
        tid = getattr(t, "id", lambda: str(t))()
        _emit({"tipo": "start", "id": tid})
        if per_test_timeout > 0:
            faulthandler.dump_traceback_later(per_test_timeout, file=sys.stderr, exit=True)
    def stopTest(self, t):
        if per_test_timeout > 0:
            faulthandler.cancel_dump_traceback_later()
        tid = getattr(t, "id", lambda: str(t))()
        st, det = esiti.get(tid, ["passato", ""])
        _emit({"tipo": "done", "id": tid, "esito": st, "dettaglio": det[:2000]})
        super().stopTest(t)
    def addSuccess(self, t): super().addSuccess(t); esiti[t.id()] = ["passato", ""]
    def addFailure(self, t, e): super().addFailure(t, e); esiti[t.id()] = ["fallito", self._exc_info_to_string(e, t)]
    def addError(self, t, e):
        super().addError(t, e)
        esiti[getattr(t, "id", lambda: str(t))()] = ["errore", self._exc_info_to_string(e, t)]
    def addSubTest(self, t, st, e):
        # Senza questo, un test che fallisce solo in un subTest non chiama né addFailure
        # né addSuccess e sparisce dal conteggio.
        super().addSubTest(t, st, e)
        if e is not None and esiti.get(t.id(), [""])[0] != "errore":
            esiti[t.id()] = ["fallito" if issubclass(e[0], t.failureException) else "errore",
                             self._exc_info_to_string(e, t)]
suite = unittest.TestSuite()
caricatore = unittest.TestLoader()
for modulo in dati["moduli_test"]:
    try:
        suite.addTests(caricatore.loadTestsFromName(modulo))
    except Exception as e:
        esiti[modulo] = ["errore", f"import fallito: {type(e).__name__}: {e}"]
        _emit({"tipo": "done", "id": modulo, "esito": "errore", "dettaglio": esiti[modulo][1]})
unittest.TextTestRunner(stream=io.StringIO(), resultclass=R).run(suite)
sys.stdout.write("\n" + "@@MARCATORE@@" + json.dumps(esiti) + "\n")
sys.stdout.flush()
""".replace("@@MARCATORE@@", MARCATORE).replace("@@EVENTO@@", MARCATORE_EVENTO)


def comando(nome, memoria="512m", piattaforma=None):
    return ["docker", "run", "--rm", "-i", "--pull", "never", "--name", nome, "--label", f"{ETICHETTA}=true",
            "--platform", piattaforma or PIATTAFORMA, "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges=true",
            "--user", "10001:10001", "--pids-limit", "64",
            "--memory", memoria, "--memory-swap", memoria, "--cpus", "2",
            "--tmpfs", "/work:rw,noexec,nosuid,nodev,size=64m,uid=10001,gid=10001,mode=700",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
            "--workdir", "/work", "--env", "PYTHONDONTWRITEBYTECODE=1",
            IMMAGINE, "python", "-I", "-c", AVVIO]


def _testo(val) -> str:
    if val is None:
        return ""
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return str(val)


def _eventi_parziali(stdout: str, stderr: str) -> tuple[dict, str | None]:
    """Ricostruisce gli esiti per test dalle righe evento emesse prima di un timeout o di un
    crash, e trova l'eventuale test rimasto bloccato."""
    test: dict = {}
    iniziato: str | None = None
    for riga in stdout.splitlines():
        if MARCATORE_EVENTO not in riga:
            continue
        try:
            ev = json.loads(riga.split(MARCATORE_EVENTO, 1)[1].strip())
        except Exception:
            continue
        tipo, tid = ev.get("tipo"), ev.get("id")
        if tipo == "start" and tid:
            iniziato = tid
        elif tipo == "done" and tid:
            test[tid] = {"esito": ev.get("esito", "errore"), "dettaglio": ev.get("dettaglio", "")}
            if iniziato == tid:
                iniziato = None
    if iniziato and iniziato not in test:
        stack = stderr[-2500:].strip()
        test[iniziato] = {"esito": "timeout",
                          "dettaglio": f"test bloccato (timeout)\n{stack}" if stack else "test bloccato (timeout)"}
    return test, iniziato


def _passati(test: dict) -> int:
    return sum(t["esito"] == "passato" for t in test.values())


def _esito(p, secondi):
    stdout, stderr = _testo(p.stdout), _testo(p.stderr)
    if MARCATORE not in stdout:
        parziali, bloccato = _eventi_parziali(stdout, stderr)
        # Il watchdog ha terminato un singolo test bloccato: è un timeout, non un crash.
        if ("Timeout (" in stderr and "Current thread" in stderr) or (bloccato is not None and p.returncode != 0):
            res = {"stato": "timeout", "secondi": secondi, "test": parziali, "passati": _passati(parziali),
                   "totale": len(parziali), "dettaglio": stderr[-2000:] or stdout[-2000:]}
            if bloccato:
                res["test_bloccato"] = bloccato
            if stderr.strip():
                res["stack_timeout"] = stderr[-2500:]
            return res
        return {"stato": "crash", "secondi": secondi, "test": parziali, "passati": _passati(parziali),
                "totale": len(parziali), "dettaglio": (stderr or stdout)[-2000:], "codice_uscita": p.returncode}
    coda = stdout.rsplit(MARCATORE, 1)[1].strip()
    try:
        # Solo la riga del marcatore: il codice sotto prova può stampare altro dopo (atexit, thread).
        esiti = json.loads(coda.splitlines()[0] if coda else "")
    except (json.JSONDecodeError, IndexError):
        return {"stato": "crash", "secondi": secondi, "test": {}, "passati": 0, "totale": 0,
                "dettaglio": "esito illeggibile dopo il marcatore: " + coda[:500], "codice_uscita": p.returncode}
    test = {k: {"esito": v[0], "dettaglio": v[1]} for k, v in esiti.items()}
    return {"stato": "completato", "secondi": secondi, "test": test, "passati": _passati(test), "totale": len(test)}


def _esito_timeout(exc: subprocess.TimeoutExpired, secondi: float) -> dict:
    stdout, stderr = _testo(exc.stdout), _testo(exc.stderr)
    parziali, bloccato = _eventi_parziali(stdout, stderr)
    res = {"stato": "timeout", "secondi": secondi, "test": parziali, "passati": _passati(parziali),
           "totale": len(parziali)}
    if bloccato:
        res["test_bloccato"] = bloccato
    if stderr.strip():
        res["stack_timeout"] = stderr[-2500:]
        res["dettaglio"] = stderr[-2000:]
    elif bloccato:
        res["dettaglio"] = f"timeout durante {bloccato}"
    return res


def _limite_per_test(timeout: float) -> float:
    if timeout <= 2:
        return max(0.5, float(timeout) * 0.75)
    return min(float(timeout) - 1.0, max(5.0, float(timeout) * 0.6))


def esegui_test(file: dict, moduli_test, timeout=60, piattaforma: str | None = None) -> dict:
    """Esegue i test nel container e restituisce l'esito per test, senza mai sollevare per i
    difetti del codice sotto prova: quelli sono dati, non errori.

    `file`: {percorso relativo: testo}, codice e test insieme. `piattaforma`: quella dichiarata
    dal demone Docker, se nota (caso Rosetta); altrimenti quella nativa dell'host.
    Solleva RuntimeError solo se Docker stesso non avvia il container.
    """
    nome = f"verice-sandbox-{uuid.uuid4().hex[:12]}"
    ingresso = json.dumps({"file": file, "moduli_test": list(moduli_test), "per_test_timeout": _limite_per_test(timeout)})
    inizio = time.monotonic()
    try:
        p = subprocess.run(comando(nome, piattaforma=piattaforma), input=ingresso, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        subprocess.run(["docker", "rm", "--force", nome], capture_output=True)
        return _esito_timeout(exc, round(time.monotonic() - inizio, 2))
    secondi = round(time.monotonic() - inizio, 2)
    if MARCATORE not in _testo(p.stdout) and p.returncode == 125:   # errore del demone o dell'immagine, non del codice
        raise RuntimeError(f"docker non ha avviato il container: {_testo(p.stderr)[:1000]}")
    return _esito(p, secondi)


_PREFISSO_DRIVE = re.compile(r"^[A-Za-z]:")
_NOME_RUNNER_LOCALE = "_esegui.py"


def _valida_percorso_relativo(rel: str, radice: Path) -> Path:
    """Valida rigorosamente `rel` come percorso relativo sicuro dentro `radice`."""
    if not isinstance(rel, str) or not rel or not rel.strip():
        raise ValueError(f"percorso file vuoto o non valido: {rel!r}")
    if "\x00" in rel:
        raise ValueError(f"percorso file contiene byte nullo: {rel!r}")
    if rel[0] in ("/", "\\") or _PREFISSO_DRIVE.match(rel):
        raise ValueError(f"percorso assoluto o con prefisso di unità non ammesso: {rel!r}")
    if PurePosixPath(rel).is_absolute() or PureWindowsPath(rel).is_absolute() or PureWindowsPath(rel).drive:
        raise ValueError(f"percorso assoluto non ammesso: {rel!r}")
    parti = re.split(r"[/\\]", rel)
    if any(p in ("", ".", "..") for p in parti):
        raise ValueError(f"componente di percorso non valido in {rel!r}")
    if "/".join(parti) == _NOME_RUNNER_LOCALE:
        raise ValueError(f"nome file riservato: {_NOME_RUNNER_LOCALE}")

    radice_res = radice.resolve()
    cur = radice
    for parte in parti:
        cur = cur / parte
        if cur.is_symlink():
            raise ValueError(f"collegamento simbolico non ammesso nel percorso: {rel!r}")
    dest = radice.joinpath(*parti)
    dest_res = dest.resolve()
    if dest_res == radice_res or not dest_res.is_relative_to(radice_res):
        raise ValueError(f"il percorso esce dalla cartella di lavoro: {rel!r}")
    return dest


def _ambiente_pulito(tmpdir: str) -> dict[str, str]:
    """Ambiente minimo per eseguire il sottoprocesso Python senza esporre variabili dell'utente."""
    env = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
        "TMP": tmpdir,
        "TEMP": tmpdir,
        "TMPDIR": tmpdir,
    }
    for chiave in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "LANG", "LC_ALL"):
        valore = os.environ.get(chiave)
        if valore:
            env[chiave] = valore
    return env


def _limiti_posix(timeout: float):
    """Restituisce `preexec_fn` best-effort su POSIX per limitare CPU e spazio indirizzi."""
    if os.name == "nt":
        return None
    try:
        import resource
    except ImportError:
        return None

    cpu_lim = max(2, int(math.ceil(float(timeout))) + 2)
    as_lim = 1024 * 1024 * 1024  # 1 GiB best-effort

    def _applica():
        for risorsa, valore in (
            (getattr(resource, "RLIMIT_CPU", None), cpu_lim),
            (getattr(resource, "RLIMIT_AS", None), as_lim),
        ):
            if risorsa is None:
                continue
            try:
                soft, hard = resource.getrlimit(risorsa)
                nuovo = valore if hard == resource.RLIM_INFINITY else min(valore, hard)
                if soft == resource.RLIM_INFINITY or nuovo < soft:
                    resource.setrlimit(risorsa, (nuovo, hard))
            except (ValueError, OSError):
                pass

    return _applica


def _termina_albero_processi(proc: subprocess.Popen) -> None:
    """Termina il processo figlio e tutti i suoi discendenti su timeout."""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
                check=False,
            )
        except Exception:
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def esegui_test_locale(file: dict[str, str], moduli_test, timeout: int = 60) -> dict:
    """Esegue i test in un sottoprocesso Python isolato (senza container Docker).

    Applica validazione stretta dei percorsi relativi in `file`, ambiente pulito (`-I -B`),
    limiti best-effort (`setrlimit` su POSIX) e terminazione dell'intero albero di processi
    su timeout (`taskkill /F /T /PID` su Windows, `killpg` su POSIX).
    Restituisce lo stesso schema di `esegui_test()` con `"isolamento": "processo_locale"`.
    """
    if not isinstance(file, dict):
        raise ValueError("`file` dev'essere un dizionario {percorso_relativo: testo}")
    moduli = [str(m) for m in moduli_test]
    payload = json.dumps({
        "file": {},
        "moduli_test": moduli,
        "per_test_timeout": _limite_per_test(timeout),
    })
    sorgente_runner = (
        AVVIO
        .replace("dati = json.load(sys.stdin)", f"dati = json.loads({json.dumps(payload)})", 1)
        .replace('workdir = dati.get("workdir") or "/work"', 'workdir = dati.get("workdir") or os.getcwd()', 1)
        .replace("faulthandler.dump_traceback_later(per_test_timeout, file=sys.stderr, exit=True)",
                 "faulthandler.dump_traceback_later(per_test_timeout, file=sys.stderr, exit=False)", 1)
    )

    with tempfile.TemporaryDirectory(prefix="verice-local-", ignore_cleanup_errors=True) as tmpdir:
        radice = Path(tmpdir)
        destinazioni: list[tuple[Path, str]] = []
        for rel, testo in file.items():
            if not isinstance(testo, str):
                raise ValueError(f"contenuto non testuale per {rel!r}")
            destinazioni.append((_valida_percorso_relativo(rel, radice), testo))
        for dest, testo in destinazioni:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(testo, encoding="utf-8", newline="\n")

        runner = radice / _NOME_RUNNER_LOCALE
        runner.write_text(sorgente_runner, encoding="utf-8", newline="\n")

        tmp_env = radice / ".verice_tmp"
        tmp_env.mkdir(exist_ok=True)
        env = _ambiente_pulito(str(tmp_env))

        cmd = [sys.executable, "-I", "-B", _NOME_RUNNER_LOCALE]
        popen_kw: dict = {
            "cwd": str(radice),
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if os.name == "nt":
            popen_kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kw["start_new_session"] = True
            preexec = _limiti_posix(timeout)
            if preexec is not None:
                popen_kw["preexec_fn"] = preexec

        inizio = time.monotonic()
        proc = subprocess.Popen(cmd, **popen_kw)
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _termina_albero_processi(proc)
            try:
                out_rimasto, err_rimasto = proc.communicate(timeout=2)
            except Exception:
                out_rimasto, err_rimasto = "", ""
            stdout_tot = _testo(exc.stdout) + _testo(out_rimasto)
            stderr_tot = _testo(exc.stderr) + _testo(err_rimasto)
            exc_norm = subprocess.TimeoutExpired(cmd, timeout, output=stdout_tot, stderr=stderr_tot)
            res = _esito_timeout(exc_norm, round(time.monotonic() - inizio, 2))
            res.setdefault("dettaglio", f"timeout dopo {timeout}s")
            res["isolamento"] = "processo_locale"
            return res

        secondi = round(time.monotonic() - inizio, 2)
        completato = subprocess.CompletedProcess(cmd, proc.returncode, stdout=stdout, stderr=stderr)
        res = _esito(completato, secondi)
        res.setdefault("dettaglio", "")
        res["isolamento"] = "processo_locale"
        return res
