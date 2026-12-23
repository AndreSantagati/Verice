"""Verice: nessun dato privato nel perimetro pubblico, e perimetro chiuso.

Scansiona ogni file del perimetro pubblico (PERIMETRO qui sotto) e fallisce se trova:
- percorsi di cartelle utente reali (la cartella personale su macOS, Windows o Linux) o nomi di
  host della macchina di sviluppo; ammessi solo i segnaposto di SEGNAPOSTO_UTENTE;
- chiavi o token con il prefisso di un servizio reale, file di segreti (.env, chiavi private);
- indirizzi email fuori dai domini riservati alla documentazione (RFC 2606/6761);
- i vecchi nomi del progetto, le cartelle interne e i file di lavoro che non si pubblicano.
In più controlla che il codice del perimetro importi solo la libreria standard, le dipendenze
dichiarate e moduli del perimetro stesso, e che la repo pubblica esportata contenga solo il perimetro.

Due disposizioni, stesso test: nella repo di sviluppo i requisiti stanno in requirements-verice.txt
e README, LICENSE, .gitignore e .gitattributes pubblici in rilascio/ (alla radice ci sono quelli del
repo di sviluppo); nella repo pubblica sono tutti alla radice e i requisiti in requirements.txt.

REGOLA: qui dentro solo espressioni regolari generiche. Nessun nome, email o sigla reale: i
pattern dei nomi interni hanno una classe di caratteri in mezzo (es. «bench[m]arks») così non
trovano sé stessi e il file si scansiona come tutti gli altri.
"""
import ast
import base64
import binascii
import re
import sys
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parents[1]
SVILUPPO = (RADICE / "requirements-verice.txt").is_file()     # altrimenti: la repo pubblica esportata
REQUISITI = "requirements-verice.txt" if SVILUPPO else "requirements.txt"
RILASCIO = "rilascio/" if SVILUPPO else ""
RADICE_PUBBLICA = ("README.md", "README.it.md", "LICENSE", ".gitignore", ".gitattributes")

# Il perimetro pubblico: cartelle (tutto il contenuto) e file singoli, relativi alla radice.
CARTELLE = ("src/verice", "src/regia", "scripts", ".github/workflows", "docs/misure")
FILE = ("src/lexical.py", "tests/conftest.py", "tests/test_regia.py", "tests/test_regia_intera.py",
        "tests/test_lexical.py", "tests/test_genera_catalogo.py", "tests/test_prova_fase1.py",
        "tests/test_benchmark_ab_sicurezza.py", "tests/test_benchmark_ab_documenti.py",
        "tests/test_benchmark_ab_documenti_duri.py", "tests/test_casi_documenti_duri.py",
        "tests/test_prova_estrazione_campi.py",
        "avvia_verice.sh", "avvia_verice.bat", "avvia_verice.command",
        REQUISITI, "requirements-dev.txt", "docs/GUIDA.md") + tuple(RILASCIO + f for f in RADICE_PUBBLICA)
# Solo nella repo di sviluppo: il diario tecnico, che non si esporta ma si controlla lo stesso.
FILE_SVILUPPO = ("docs/" + "VERICE.md",)
if SVILUPPO:
    FILE += FILE_SVILUPPO
SCHEMI = ("tests/test_verice*.py",)
SALTA_NOMI = {".DS_Store"}
SALTA_CARTELLE = {"__pycache__", ".pytest_cache"}


def file_del_perimetro() -> list[Path]:
    out = []
    for c in CARTELLE:
        out += [p for p in (RADICE / c).rglob("*") if p.is_file() and p.name not in SALTA_NOMI
                and not SALTA_CARTELLE & set(p.relative_to(RADICE).parts) and p.suffix != ".pyc"]
    out += [RADICE / f for f in FILE]
    for s in SCHEMI:
        out += sorted(RADICE.glob(s))
    return sorted(set(out))


PERIMETRO = file_del_perimetro()


def _testo(p: Path) -> str:
    return p.read_bytes().decode("utf-8", errors="replace")


def _trovati(regola: re.Pattern, ammesso=lambda m: False) -> list[str]:
    out = []
    for p in PERIMETRO:
        for n, riga in enumerate(_testo(p).splitlines(), 1):
            for m in regola.finditer(riga):
                if not ammesso(m):
                    out.append(f"{p.relative_to(RADICE)}:{n}: {m.group(0)[:80]}")
    return out


def test_il_perimetro_esiste_ed_e_completo():
    for f in FILE:
        assert (RADICE / f).is_file(), f
    for c in CARTELLE:
        assert (RADICE / c).is_dir(), c
    nomi = {p.relative_to(RADICE).as_posix() for p in PERIMETRO}
    assert {"src/verice/__main__.py", "src/verice/server.py", "src/verice/static/index.html",
            "tests/test_verice_anti_leak.py"} <= nomi
    assert len(PERIMETRO) > 100


# ── 1. percorsi utente e nomi di host ───────────────────────────────────────

SEGNAPOSTO_UTENTE = {"utente", "<utente>", "nessuno", "deploy"}
PERCORSO_UTENTE = re.compile(r"(?:/Users/|/home/|\b[A-Za-z]:(?:\\{1,2}|/)Users(?:\\{1,2}|/))(<[^>\s]+>|[^/\\\s\"'`<>()|]+)")
# I nomi che macOS e Windows danno da soli alla macchina (quelli con «MacBook» e il suffisso .local,
# «DESKTOP-» e sette caratteri), e qualunque nome di macchina citato come tale (nodo, hostname).
HOST = re.compile(r"(?i:\b[\w-]*(?:macbook|imac|mac-mini|mac-studio)[\w-]*\.(?:local|lan|home)\b)|\bDESKTOP-[A-Z0-9]{6,}\b"
                  r"|(?i:\b(?:nodo|hostname|host name|nome (?:del|della) (?:computer|macchina)|computername)\s*[:=]?\s*`[^`]+`)")


def test_nessun_percorso_di_una_cartella_utente_reale():
    assert _trovati(PERCORSO_UTENTE, lambda m: m.group(1) in SEGNAPOSTO_UTENTE) == []


def test_nessun_nome_di_host_della_macchina_di_sviluppo():
    assert _trovati(HOST) == []


# ── 2. segreti ───────────────────────────────────────────────────────────────

TOKEN = re.compile(r"\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{16,}|gh[poursa]_[A-Za-z0-9]{16,}"
                   r"|github_pat_[A-Za-z0-9_]{16,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,})")
# Intestazione più materiale di chiave (anche con «\\n» scritto in una stringa): la sola intestazione
# serve ai test che la mascherano.
CHIAVE_PRIVATA = re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----(?:\\n|\s)+([A-Za-z0-9+/=]{40,})")


def _chiave_vera(testo: str) -> bool:
    """Una chiave dei test si dichiara finta nel contenuto: il corpo base64 decodificato lo dice."""
    for m in CHIAVE_PRIVATA.finditer(testo):
        corpo = m.group(1)
        try:
            chiaro = base64.b64decode(corpo + "=" * (-len(corpo) % 4)).upper()
        except (binascii.Error, ValueError):
            return True
        if b"FINT" not in chiaro and b"FAKE" not in chiaro:
            return True
    return False
AUTENTICAZIONE = re.compile(r"(?i)\b(?:authorization:\s*bearer|cookie:\s*\w+=)\s*([A-Za-z0-9._~+/-]{20,})")
# Un token è palesemente sintetico se lo dichiara: solo questi segni lo rendono ammesso nei test.
SINTETICO = re.compile(r"(?i)finto|fake|esempio|example|canary|dummy|x{6,}|0{6,}")
FILE_SEGRETI = re.compile(r"(?i)^(?:\.env(?:\..*)?|.*\.pem|.*\.key|id_(?:rsa|ed25519|ecdsa)(?:\.pub)?|.*\.p12|.*\.pfx)$")


def test_nessun_token_con_il_prefisso_di_un_servizio_reale():
    assert _trovati(TOKEN, lambda m: bool(SINTETICO.search(m.group(0)))) == []
    assert [p.name for p in PERIMETRO if _chiave_vera(_testo(p))] == []
    assert _trovati(AUTENTICAZIONE, lambda m: not _credenziale_vera(m.group(1))) == []


def _credenziale_vera(token: str) -> bool:
    """Un JWT con payload e firma di pochi caratteri («eyJ….x.y») è una forma, non una credenziale."""
    if SINTETICO.search(token):
        return False
    parti = token.split(".")
    if len(parti) == 3 and parti[0].startswith("eyJ"):
        return len(parti[1]) + len(parti[2]) >= 20
    return True


def test_nessun_file_di_segreti_nel_perimetro():
    assert [p.name for p in PERIMETRO if FILE_SEGRETI.match(p.name)] == []


# ── 3. email ─────────────────────────────────────────────────────────────────

EMAIL = re.compile(r"(?<![\w.%+-])[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})\b")
DOMINI_RISERVATI = re.compile(r"(?i)^(?:(?:[\w-]+\.)*example\.(?:com|org|net)|(?:[\w-]+\.)*(?:example|invalid|test|localhost))$")


def _email_ammessa(m: re.Match) -> bool:
    if DOMINI_RISERVATI.match(m.group(1)):
        return True
    prima = m.string[:m.start()]
    # «https://utente:password@host»: credenziali in un URL (i test che le rifiutano), non un'email.
    return bool(re.search(r"://[^\s/@]*:$", prima))


def test_solo_email_su_domini_riservati_alla_documentazione():
    assert _trovati(EMAIL, _email_ammessa) == []


# ── 4. vecchi nomi, cartelle interne e file di lavoro ───────────────────────

INTERNI = re.compile(
    # il vecchio nome del prodotto, in ogni grafia, anche subito dopo un «\\n» o «\\t» scritto in una stringa
    r"(?i)(?:(?<![a-zà-ÿ])|(?<=\\[ntr]))s[aá]mo(?![a-zà-ÿ])"
    r"|\bbench[m]arks[/.\\]|HAND[O]FF|repomix-outpu[t]|src_analysi[s]"
    r"|avvia_studi[o]|requirements-studi[o]|test_studi[o]|src[/\\]studi[o]\b|-m studi[o]\b"
    r"|(?:from|import) studi[o]\b|(?<![\w.])studi[o]\.(?:js|css|server|locale|motori|rapporto)\b"
    # i documenti interni del repo: in docs/ si nominano solo GUIDA.md (pubblico) e il diario tecnico
    # della repo di sviluppo, che nella repo pubblica non c'è e lo controlla il test dei rimandi
    # («docs/guida.md» dei progetti finti nei test resta ammesso)
    r"|(?-i:\bdocs/(?!(?:GUIDA|VERICE)\.md\b)[A-Z][A-Z_-]*\.md\b)|\bdocs/(?:cicl[i]|revi[e]ws|archivi[o]|researc[h])\b"
    # anche citati senza cartella o come link relativo: ammessi solo i nomi d'uso delle repo pubbliche
    r"|(?-i:(?<![\w/-])(?!(?:VERICE|GUIDA|README|LICENSE|CHANGELOG|CONTRIBUTING|SECURITY|NOTICE)\.md\b)[A-Z][A-Z_-]{2,}\.md\b)"
    r"|\.clau[d]e/|/memor[y]/[\w-]+\.md")


def test_nessun_riferimento_ai_vecchi_nomi_o_a_file_interni():
    assert _trovati(INTERNI) == []


# ── 4b. URL di GitHub: solo la repo pubblica ufficiale o segnaposto palesi ───

# La repo ufficiale si legge dal codice (una sola fonte): qui non si riscrive nessun nome utente.
sys.path.insert(0, str(RADICE / "src"))
from verice.catalogo_remoto import REPO_PUBBLICO  # noqa: E402

GITHUB = re.compile(r"(?i)\b(?:github\.com|raw\.githubusercontent\.com)/([\w.-]+)/([\w.-]+)")
PROPRIETARI_SEGNAPOSTO = {"fork", "utente", "esempio", "example", "a"}
# Da qui scripts/installa_strumenti.py scarica trivy, con versione e SHA-256 fissati: solo questa repo.
REPO_STRUMENTI = {"aquasecurity/trivy"}


def _github_ammesso(m: re.Match) -> bool:
    repo = re.sub(r"\.git$", "", m.group(2))          # «git clone …/verice.git» è la stessa repo
    return (f"{m.group(1)}/{repo}".lower() in {REPO_PUBBLICO.lower(), *REPO_STRUMENTI}
            or m.group(1).lower() in PROPRIETARI_SEGNAPOSTO)


def test_la_repo_pubblica_ufficiale_e_quella_del_catalogo():
    from verice.catalogo_remoto import URL_CATALOGO_PREDEFINITO
    assert REPO_PUBBLICO.count("/") == 1 and REPO_PUBBLICO.split("/")[1] == "verice"
    assert URL_CATALOGO_PREDEFINITO == (f"https://raw.githubusercontent.com/{REPO_PUBBLICO}/main/"
                                        "src/verice/catalogo_modelli.json")


def test_gli_url_di_github_puntano_solo_alla_repo_ufficiale():
    assert _trovati(GITHUB, _github_ammesso) == []


# ── 5. perimetro chiuso: cosa si importa ────────────────────────────────────

def _dipendenze_dichiarate(nome: str = REQUISITI) -> set[str]:
    nomi = set()
    for riga in (RADICE / nome).read_text(encoding="utf-8").splitlines():
        riga = riga.split("#", 1)[0].strip()
        if riga:
            nomi.add(re.split(r"[\[<>=!~; ]", riga, maxsplit=1)[0].lower().replace("-", "_"))
    return nomi


# Portate da fastapi (che le dichiara lei); facoltative, usate solo se installate a parte; solo test.
TRANSITIVE = {"starlette", "anyio", "pydantic"}
FACOLTATIVE = {"docling", "docx", "_percorsi_locali"}
SOLO_TEST = {"pytest", "websockets"}


def _moduli_del_perimetro() -> set[str]:
    nomi = {"verice", "regia", "lexical", "conftest"}
    nomi |= {p.stem for p in PERIMETRO if p.parent in (RADICE / "tests", RADICE / "scripts") and p.suffix == ".py"}
    return nomi


def _import_assoluti(albero: ast.AST):
    for nodo in ast.walk(albero):
        if isinstance(nodo, ast.Import):
            for a in nodo.names:
                yield nodo.lineno, a.name.split(".")[0]
        elif isinstance(nodo, ast.ImportFrom) and nodo.level == 0 and nodo.module:
            yield nodo.lineno, nodo.module.split(".")[0]


def test_il_codice_del_perimetro_importa_solo_dal_perimetro_e_dalle_dipendenze():
    ammessi = (set(sys.stdlib_module_names) | _dipendenze_dichiarate() | TRANSITIVE | FACOLTATIVE | SOLO_TEST
               | _moduli_del_perimetro())
    fuori = []
    for p in PERIMETRO:
        if p.suffix != ".py":
            continue
        for riga, modulo in _import_assoluti(ast.parse(_testo(p))):
            if modulo not in ammessi:
                fuori.append(f"{p.relative_to(RADICE)}:{riga}: {modulo}")
    assert fuori == []


def test_le_dipendenze_dichiarate_sono_quelle_attese():
    """Zero dipendenze nuove: se cambia, è una scelta da fare apposta (e qui si aggiorna)."""
    assert _dipendenze_dichiarate() == {"fastapi", "uvicorn", "httpx", "pypdf"}
    # quelle dei soli test: i moduli di SOLO_TEST, niente di più
    assert _dipendenze_dichiarate("requirements-dev.txt") == SOLO_TEST


# ── 6. i rimandi fra file puntano a file che ci sono ────────────────────────

# Un documento di docs/ (nome in maiuscolo) citato ovunque nel perimetro, e i link relativi dei
# documenti pubblici.
CITAZIONE_DOC = re.compile(r"(?<![\w/.-])docs/([A-Z][A-Z_-]*\.md)\b")
LINK_MD = re.compile(r"\]\(([^)\s]+)\)")


def _nella_radice_pubblica(rel: str) -> Path:
    """Il file come sta in questa disposizione (README, LICENSE… sotto rilascio/ nello sviluppo)."""
    return RADICE / (RILASCIO + rel if rel in RADICE_PUBBLICA else rel)


def test_i_documenti_citati_in_docs_esistono():
    mancanti = []
    for p in PERIMETRO:
        for n, riga in enumerate(_testo(p).splitlines(), 1):
            for m in CITAZIONE_DOC.finditer(riga):
                if not (RADICE / "docs" / m.group(1)).is_file():
                    mancanti.append(f"{p.relative_to(RADICE)}:{n}: {m.group(0)}")
    assert mancanti == []


def test_i_link_relativi_dei_documenti_pubblici_funzionano():
    rotti = []
    for rel in ("README.md", "README.it.md", "docs/GUIDA.md"):
        sorgente = _nella_radice_pubblica(rel)
        base = Path(rel).parent
        for m in LINK_MD.finditer(_testo(sorgente)):
            destinazione = m.group(1).split("#", 1)[0]
            if not destinazione or re.match(r"[a-z]+:", destinazione):
                continue                     # ancora nella stessa pagina, o URL assoluto
            relativo = (base / destinazione).as_posix()
            relativo = re.sub(r"(^|/)[^/]+/\.\./", r"\1", relativo)
            if not _nella_radice_pubblica(relativo).exists():
                rotti.append(f"{rel}: {m.group(1)}")
    assert rotti == []


# ── 7. la repo pubblica esportata contiene solo il perimetro ────────────────

SALTA_ESTERNI = {".git", ".venv", "venv", ".mypy_cache", ".ruff_cache"}


def test_la_repo_pubblica_contiene_solo_il_perimetro():
    if SVILUPPO:
        pytest.skip("repo di sviluppo: il controllo vale per la copia pubblica esportata")
    presenti = {p for p in RADICE.rglob("*") if p.is_file() and p.name not in SALTA_NOMI
                and not (SALTA_CARTELLE | SALTA_ESTERNI) & set(p.relative_to(RADICE).parts)
                and p.suffix != ".pyc"}
    assert sorted(p.relative_to(RADICE).as_posix() for p in presenti - set(PERIMETRO)) == []


# ── il test controlla davvero (non è verde per difetto) ─────────────────────

@pytest.mark.parametrize("regola,campione,ammesso", [
    (PERCORSO_UTENTE, "/Users/" + "mario.rossi/progetto", lambda m: m.group(1) in SEGNAPOSTO_UTENTE),
    (PERCORSO_UTENTE, "C:\\" + "Users\\Mario\\Documents", lambda m: m.group(1) in SEGNAPOSTO_UTENTE),
    (PERCORSO_UTENTE, "/home/" + "mrossi/.ssh", lambda m: m.group(1) in SEGNAPOSTO_UTENTE),
    (HOST, "ssh mario-mac" + "book-pro.local", lambda m: False),
    (HOST, "DESKTOP-" + "AB12CD3", lambda m: False),
    (HOST, "PC fisso (nodo " + "`PC-DI-MARIO`, 16 GB)", lambda m: False),
    (TOKEN, "hf_" + "a1B2c3D4e5F6g7H8i9J0", lambda m: False),
    (TOKEN, "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1", lambda m: False),
    (TOKEN, "AKIA" + "ABCDEFGHIJKLMNOP", lambda m: False),
    (AUTENTICAZIONE, "Authorization: Bearer " + "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJhX3Zlcm8",
     lambda m: not _credenziale_vera(m.group(1))),
    (CHIAVE_PRIVATA, "-----BEGIN OPENSSH " + "PRIVATE KEY-----\n" + base64.b64encode(b"x" * 60).decode(),
     lambda m: not _chiave_vera(m.string)),
    (EMAIL, "scrivi a mario.rossi" + "@azienda.it", _email_ammessa),
    (INTERNI, "vedi " + "bench" + "marks/risultati", lambda m: False),
    (INTERNI, "from " + "bench" + "marks.banco import x", lambda m: False),
    (INTERNI, "S" + "ÁMO Studio", lambda m: False),
    (INTERNI, "euro.\\n" + "S" + "AMO_X_OK", lambda m: False),
    (INTERNI, "github.com/" + REPO_PUBBLICO.split("/")[0] + "/S" + "AMO-AI", lambda m: False),
    (GITHUB, "https://github.com/mario" + "/progetto", _github_ammesso),
    (GITHUB, "https://github.com/" + REPO_PUBBLICO.split("/")[0] + "/altra.git", _github_ammesso),
    (GITHUB, "https://raw.githubusercontent.com/" + REPO_PUBBLICO.split("/")[0] + "/altra-repo/main/x", _github_ammesso),
    (INTERNI, "python -m " + "stud" + "io", lambda m: False),
    (INTERNI, "docs/" + "APPUN" + "TI.md", lambda m: False),
    (INTERNI, "docs/" + "cicli/003.md", lambda m: False),
    (INTERNI, "vedi [nota](" + "APPUN" + "TI.md)", lambda m: False),
    (INTERNI, "docs/" + "GUIDA_INTER" + "NA.md", lambda m: False),
    (CITAZIONE_DOC, "vedi docs/" + "MANCAN" + "TE.md", lambda m: (RADICE / "docs" / m.group(1)).is_file()),
])
def test_le_regole_trovano_i_casi_veri(regola, campione, ammesso):
    assert any(not ammesso(m) for m in regola.finditer(campione))


@pytest.mark.parametrize("regola,campione,ammesso", [
    (PERCORSO_UTENTE, "/Users/utente/progetto", lambda m: m.group(1) in SEGNAPOSTO_UTENTE),
    (PERCORSO_UTENTE, "/Users/<utente>/progetto", lambda m: m.group(1) in SEGNAPOSTO_UTENTE),
    (EMAIL, "audit@esterno.invalid", _email_ammessa),
    (EMAIL, "nome@example.com", _email_ammessa),
    (EMAIL, "https://utente:segreto@host.example/x", _email_ammessa),
    (TOKEN, "sk-" + "FINTO0000000000000000", lambda m: bool(SINTETICO.search(m.group(0)))),
    (INTERNI, "LM Studio e llama.cpp", lambda m: False),
    (INTERNI, "docs/GUIDA.md e docs/" + "VERICE.md", lambda m: False),
    (INTERNI, "README.md e docs/guida.md", lambda m: False),
    (GITHUB, f"https://github.com/{REPO_PUBBLICO}", _github_ammesso),
    (GITHUB, f"git clone https://github.com/{REPO_PUBBLICO}.git", _github_ammesso),
    (GITHUB, "https://raw.githubusercontent.com/fork/verice/prova/catalogo.json", _github_ammesso),
    (INTERNI, "GET /docs/openapi.json", lambda m: False),
    (INTERNI, '{"docs", "bench' + 'marks", "bench"}', lambda m: False),
    (HOST, "nas.local e acme.local", lambda m: False),
])
def test_le_regole_lasciano_passare_i_segnaposto(regola, campione, ammesso):
    assert all(ammesso(m) for m in regola.finditer(campione))
