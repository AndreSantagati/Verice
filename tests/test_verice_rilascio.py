"""Verice: i file della repo pubblica (licenza, README nelle due lingue, guida, requisiti dei test).

Valgono in tutte e due le disposizioni: nella repo di sviluppo README, LICENSE, .gitignore e
.gitattributes pubblici stanno in rilascio/ e i requisiti in requirements-verice.txt; nella repo
pubblica esportata stanno alla radice e i requisiti in requirements.txt.
"""
import re
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parents[1]
SVILUPPO = (RADICE / "requirements-verice.txt").is_file()
PUBBLICA = RADICE / "rilascio" if SVILUPPO else RADICE
REQUISITI = RADICE / ("requirements-verice.txt" if SVILUPPO else "requirements.txt")


def _leggi(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def _titoli(testo: str) -> list[int]:
    """Il livello dei titoli Markdown, fuori dai blocchi di codice."""
    livelli, codice = [], False
    for riga in testo.splitlines():
        if riga.startswith("```"):
            codice = not codice
        elif not codice and (m := re.match(r"(#{1,6}) ", riga)):
            livelli.append(len(m.group(1)))
    return livelli


def _blocchi_di_codice(testo: str) -> list[str]:
    return re.findall(r"```[^\n]*\n(.*?)```", testo, flags=re.S)


# ── licenza ────────────────────────────────────────────────────────────────

def test_licenza_apache_2_completa_con_il_copyright_nell_appendice():
    testo = _leggi(PUBBLICA / "LICENSE")
    assert testo.lstrip().startswith("Apache License")
    assert "Version 2.0, January 2004" in testo and "http://www.apache.org/licenses/" in testo
    # tutte e nove le sezioni del testo standard, e l'appendice
    for n, nome in enumerate(("Definitions", "Grant of Copyright License", "Grant of Patent License",
                              "Redistribution", "Submission of Contributions", "Trademarks",
                              "Disclaimer of Warranty", "Limitation of Liability",
                              "Accepting Warranty or Additional Liability"), 1):
        assert f"{n}. {nome}." in testo, nome
    assert "END OF TERMS AND CONDITIONS" in testo and "APPENDIX: How to apply the Apache License" in testo
    appendice = testo.split("END OF TERMS AND CONDITIONS", 1)[1]
    # il titolare scritto per esteso nell'appendice (qui solo la forma: anno e un nome)
    assert re.search(r"(?m)^\s*Copyright 2026 \S+ \S+\s*$", appendice)
    assert "[yyyy]" not in appendice and "[name of copyright owner]" not in appendice


# ── README nelle due lingue ─────────────────────────────────────────────────

def test_readme_con_il_selettore_di_lingua_in_prima_riga():
    assert _leggi(PUBBLICA / "README.md").splitlines()[0] == "English | [Italiano](README.it.md)"
    assert _leggi(PUBBLICA / "README.it.md").splitlines()[0] == "[English](README.md) | Italiano"


def test_readme_inglese_e_italiano_sono_speculari():
    en, it = _leggi(PUBBLICA / "README.md"), _leggi(PUBBLICA / "README.it.md")
    assert _titoli(en) == _titoli(it) and len(_titoli(en)) >= 6
    # stessi comandi, parola per parola
    assert _blocchi_di_codice(en) == _blocchi_di_codice(it)
    # stessi numeri (le misure non cambiano con la lingua; virgola o punto decimale a parte)
    numeri = lambda t: sorted(re.sub(r"(?<=\d)[.,](?=\d{3}\b)", "", n).replace(",", ".")
                              for n in re.findall(r"\d[\d.,]*\d|\d", t))
    assert numeri(en) == numeri(it)


@pytest.mark.parametrize("nome", ["README.md", "README.it.md"])
def test_readme_dice_cosa_serve_e_come_si_avvia(nome):
    testo = _leggi(PUBBLICA / nome)
    for pezzo in ("127.0.0.1", "trust_env=False", "Ollama", "LM Studio", "llama-server",
                  "git clone https://github.com/", "./avvia_verice.sh", "avvia_verice.command",
                  "avvia_verice.bat", "--browser", "--no-browser", "--resta-aperto",
                  "nist_800_30", "iso_27005", "owasp_risk", "do326a_356a_355a",
                  "docs/GUIDA.md", "Apache-2.0", "Python 3.11"):
        assert pezzo in testo, pezzo
    # nessun superlativo da volantino
    assert not re.search(r"(?i)\b(?:revolutionary|blazing|cutting-edge|game-chang|rivoluzionari|"
                         r"all'avanguardia|incredibil|straordinari)", testo)


@pytest.mark.parametrize("nome", ["README.md", "README.it.md"])
def test_readme_riporta_la_fase_1_come_sta_nel_rapporto(nome):
    """Una riga per modello e dominio, con gli stessi conti di t1.md, esito negativo compreso."""
    testo, rel = _leggi(PUBBLICA / nome), "docs/misure/fase1_risultati/t1.md"
    assert f"({rel})" in testo
    rapporto = _leggi(RADICE / rel)
    attese = re.findall(r"^\| (\S+) \| (carte_di_casa|cti) \| \*\*(non passa|non conclusivo|passa)\*\* \|", rapporto, re.M)
    assert len(attese) == 6 and not any(esito == "passa" for *_, esito in attese)
    righe = [[c.strip() for c in r.strip("|").split("|")] for r in testo.splitlines() if r.startswith("| `")]
    viste = []
    for (modello, dominio, esito), riga in zip(attese, righe, strict=True):
        sezione = rapporto.split(f"## {modello} · {dominio} (", 1)[1].split("\n## ", 1)[0]
        conti = {m[0]: m[1:] for m in re.findall(r"^\| (Nudo|Vincolato|Prova) \| (\d+)/300 \| (\d+) \(.*?\| ([\d.]+) s \|", sezione, re.M)}
        nudo, prova = conti["Nudo"], conti["Prova"]
        assert riga[0] == f"`{modello}`"
        assert riga[2:6] == [f"{nudo[0]}/300", nudo[1], prova[1], nudo[2].replace(".", "," if nome.endswith(".it.md") else ".") + " s"]
        viste.append((riga[1], esito == "non passa", riga[6]))
    assert len({(d, e) for d, p, e in viste}) == 3      # due domini, e «non conclusivo» non si confonde con «non passa»
    # Gemma 4 E4B è misurato a parte, solo senza prova.
    a_parte = "docs/misure/fase1_risultati/t1_gemma4_e4b_nudo.md"
    assert f"({a_parte})" in testo
    for giusti in re.findall(r"^\| Nudo \| (\d+/300) \|", _leggi(RADICE / a_parte), re.M):
        assert giusti in testo, giusti
    for limite in (("60 synthetic", "one PC", "to be confirmed") if nome == "README.md" else
                   ("60 testi sintetici", "un solo PC", "da confermare")):
        assert limite in re.sub(r"\s+", " ", testo), limite


def test_i_flag_citati_nel_readme_esistono():
    import verice.__main__ as avvio
    sorgente = Path(avvio.__file__).read_text(encoding="utf-8")
    for flag in ("--browser", "--no-browser", "--resta-aperto"):
        assert f'"{flag}"' in sorgente, flag


# ── guida tecnica ──────────────────────────────────────────────────────────

def test_guida_tecnica_asciutta_e_completa():
    testo = _leggi(RADICE / "docs" / "GUIDA.md")
    righe = len(testo.splitlines())
    assert 150 <= righe <= 250, righe
    for pezzo in ("src/verice/", "src/regia/", "src/lexical.py", "127.0.0.1", "trust_env=False",
                  "X-Verice", "manifest.json", "plugin.py", "VERICE_DATI", "VERICE_VESTITI_ESTERNI",
                  "VERICE_CATALOGO_URL", "VERICE_CHROME", "pytest", "requirements-dev.txt", "Terminale"):
        assert pezzo in testo, pezzo


def test_le_variabili_verice_della_guida_esistono_nel_codice():
    codice = "".join(_leggi(p) for p in (RADICE / "src" / "verice").rglob("*.py"))
    codice += "".join(_leggi(p) for p in (RADICE / "tests").glob("*.py"))
    for var in set(re.findall(r"\bVERICE_[A-Z_]+\b", _leggi(RADICE / "docs" / "GUIDA.md"))):
        assert var in codice, var


# ── requisiti ──────────────────────────────────────────────────────────────

def _pacchetti(p: Path) -> list[str]:
    return [r.split("#", 1)[0].strip() for r in _leggi(p).splitlines() if r.split("#", 1)[0].strip()]


def test_requisiti_dei_test_minimi():
    nomi = {re.split(r"[\[<>=!~; ]", r, maxsplit=1)[0].lower() for r in _pacchetti(RADICE / "requirements-dev.txt")}
    assert nomi == {"pytest", "websockets"}


def test_i_requisiti_dei_test_non_ripetono_quelli_di_verice():
    assert not set(_pacchetti(RADICE / "requirements-dev.txt")) & set(_pacchetti(REQUISITI))


# ── .gitignore e .gitattributes pubblici ────────────────────────────────────

def test_gitignore_pubblico_esclude_ambienti_cache_e_dati():
    regole = {r.strip() for r in _leggi(PUBBLICA / ".gitignore").splitlines() if r.strip() and not r.startswith("#")}
    for r in (".venv/", "__pycache__/", ".pytest_cache/", ".DS_Store", ".env", ".idea/", ".vscode/"):
        assert r in regole, r
    # non nasconde file del perimetro
    assert not regole & {"*.md", "*.json", "*.bat", "*.command", "*.sh", "src/", "tests/", "docs/"}


def test_gitattributes_pubblico_fissa_i_fine_riga_dei_lanciatori():
    regole = {r.split()[0]: r.split()[1:] for r in _leggi(PUBBLICA / ".gitattributes").splitlines()
              if r.strip() and not r.startswith("#")}
    assert "eol=lf" in regole["*.sh"] and "eol=lf" in regole["*.command"] and "eol=crlf" in regole["*.bat"]


def test_il_vestito_di_esempio_della_guida_si_carica_e_risponde(tmp_path, monkeypatch):
    """L'esempio della guida, copiato così com'è, è un vestito valido: non può invecchiare."""
    from verice import motori
    from verice import vestiti as V
    testo = _leggi(RADICE / "docs" / "GUIDA.md")
    manifest = re.search(r"```json\n(.*?)```", testo, flags=re.S).group(1)
    plugin = re.search(r"```python\n(.*?)```", testo, flags=re.S).group(1)
    vid = re.search(r'"id": "(\w+)"', manifest).group(1)
    (tmp_path / vid).mkdir()
    (tmp_path / vid / "manifest.json").write_text(manifest, encoding="utf-8")
    (tmp_path / vid / "plugin.py").write_text(plugin, encoding="utf-8")
    chiamate = []

    def finto(motore, modello, messaggi, **kw):
        chiamate.append(messaggi)
        yield {"tipo": "testo", "testo": "- punto"}
        yield {"tipo": "fine", "motivo": "stop"}
    monkeypatch.setattr(motori, "chat_stream", finto)
    registro = V.carica(interni=None, esterni=tmp_path, consenti_esterni=True)
    assert registro.scartati == [] and list(registro.vestiti) == [vid]
    contesto = V.Contesto(conversazione="c1", testo="un testo lungo", storia=[], motore=object(),
                          modello="m", max_token=512)
    eventi = list(registro.vestiti[vid].istanza.esegui(contesto))
    assert [e["tipo"] for e in eventi] == ["stato", "testo", "fine"]
    assert chiamate[0][-1] == {"role": "user", "content": "un testo lungo"}
