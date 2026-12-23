"""Strumenti di sicurezza: si trovano fuori dal PATH e si installano dal lanciatore. Niente rete né processi veri."""
import hashlib
import io
import json
import os
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RADICE / "scripts"))
import installa_strumenti as I  # noqa: E402
from verice import strumenti as S  # noqa: E402

EXE = ".exe" if os.name == "nt" else ""


@pytest.fixture(autouse=True)
def isolato(tmp_path, monkeypatch):
    """Cartella dati, PATH e Python finti: gli strumenti veri di chi lancia i test non contano."""
    monkeypatch.setenv("VERICE_DATI", str(tmp_path / "dati"))
    vuota = tmp_path / "vuota"
    vuota.mkdir()
    monkeypatch.setenv("PATH", str(vuota))
    monkeypatch.setattr(S, "_cartelle_nmap", lambda: [tmp_path / "Nmap"])
    monkeypatch.setattr(S.sys, "executable", str(tmp_path / "venv" / "python"))
    monkeypatch.setattr(I.subprocess, "run", lambda *a, **k: pytest.fail("processo vero"))
    monkeypatch.setattr(I.urllib.request, "urlopen", lambda *a, **k: pytest.fail("rete vera"))


def _programma(cartella: Path, nome: str) -> Path:
    cartella.mkdir(parents=True, exist_ok=True)
    p = cartella / (nome + EXE)
    p.write_bytes(b"x")
    p.chmod(0o755)
    return p


def _voci():
    return os.environ["PATH"].split(os.pathsep)


# ---------- ricerca ----------

def test_programma_nella_venv_di_verice_si_trova_anche_senza_attivarla(tmp_path):
    """Il difetto del portatile nuovo: `pip install` in .venv non bastava."""
    _programma(tmp_path / "venv", "semgrep")
    trovati = S.assicura_nel_path()
    assert trovati["semgrep"] and trovati["bandit"] is None
    assert __import__("shutil").which("semgrep")                     # ora lo vede chiunque lo cerchi per nome


def test_ogni_strumento_nella_sua_cartella_e_path_in_coda_senza_doppioni(tmp_path):
    base = S.cartella_strumenti()
    python = S.cartella_programmi(base / "python")
    for cartella, nome in ((python, "bandit"), (python, "semgrep"), (base / "trivy", "trivy"), (tmp_path / "Nmap", "nmap")):
        _programma(cartella, nome)
    prima = _voci()
    assert all(S.assicura_nel_path().values())
    assert _voci()[:len(prima)] == prima and len(_voci()) == len(prima) + 3
    S.assicura_nel_path()
    assert len(_voci()) == len(prima) + 3


def test_quello_gia_nel_path_vince(tmp_path):
    suo = _programma(tmp_path / "vuota", "trivy")
    _programma(S.cartella_strumenti() / "trivy", "trivy")
    prima = _voci()
    assert Path(S.assicura_nel_path()["trivy"]).parent == suo.parent and _voci() == prima


def test_niente_strumenti_niente_modifiche_al_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _programma(tmp_path, "trivy")                                    # nella cartella corrente: non vale
    prima = _voci()
    assert S.assicura_nel_path()["trivy"] is None and _voci() == prima


# ---------- scaricamento ----------

def _apri(dati):
    return lambda url, timeout: io.BytesIO(dati)


def test_scarica_tiene_solo_il_file_con_l_impronta_giusta(tmp_path):
    dest = tmp_path / "x" / "file"
    with pytest.raises(I.ErroreInstallazione, match="SHA-256"):
        I.scarica("https://esempio.invalid/f", "0" * 64, dest, apri=_apri(b"manomesso"))
    assert list(dest.parent.iterdir()) == []
    I.scarica("https://esempio.invalid/f", hashlib.sha256(b"buono").hexdigest(), dest, apri=_apri(b"buono"))
    assert dest.read_bytes() == b"buono" and list(dest.parent.iterdir()) == [dest]


def test_scarica_senza_rete_e_oltre_il_tetto(tmp_path, monkeypatch):
    def giu(url, timeout):
        raise OSError("rete")
    with pytest.raises(I.ErroreInstallazione, match="connessione"):
        I.scarica("https://esempio.invalid/f", "0" * 64, tmp_path / "f", apri=giu)
    monkeypatch.setattr(I, "MAX_SCARICO", 3)
    with pytest.raises(I.ErroreInstallazione, match="grande"):
        I.scarica("https://esempio.invalid/f", "0" * 64, tmp_path / "f", apri=_apri(b"12345"))


def test_versioni_e_indirizzi_fissati():
    assert set(I.VERSIONI) == set(S.STRUMENTI)
    assert all(len(sha) == 64 and int(sha, 16) for _, sha in [*I.FILE_TRIVY.values(), ("", I.SHA_NMAP)])
    assert I.URL_TRIVY.startswith("https://github.com/aquasecurity/trivy/") and I.URL_NMAP.startswith("https://nmap.org/")


@pytest.mark.parametrize("tipo", ["zip", "tar.gz"])
def test_trivy_estrae_solo_il_programma(tmp_path, monkeypatch, tipo):
    nome, buf = "trivy" + EXE, io.BytesIO()
    if tipo == "zip":
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("../fuori.txt", "no")
            z.writestr(nome, "programma")
    else:
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            for n, d in (("../fuori.txt", b"no"), (nome, b"programma")):
                voce = tarfile.TarInfo(n)
                voce.size = len(d)
                t.addfile(voce, io.BytesIO(d))
    monkeypatch.setattr(I, "FILE_TRIVY", {I._macchina(): ("t." + tipo, hashlib.sha256(buf.getvalue()).hexdigest())})
    vera = I.scarica
    monkeypatch.setattr(I, "scarica", lambda u, s, d: vera(u, s, d, apri=_apri(buf.getvalue())))
    I.installa_trivy()
    cartella = S.cartella_strumenti() / "trivy"
    assert [p.name for p in cartella.iterdir()] == [nome] and (cartella / nome).read_bytes() == b"programma"
    assert not (cartella.parent / "fuori.txt").exists()


# ---------- domanda, rifiuto, errori ----------

@pytest.fixture
def terminale(monkeypatch):
    chieste, installate = [], []
    monkeypatch.setattr(I.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(I, "installa", lambda m: installate.append(m) or {})

    def rispondi(r):
        def finto(testo):
            chieste.append(testo)
            if r is None:
                raise EOFError
            return r
        monkeypatch.setattr("builtins.input", finto)
        return chieste, installate
    return rispondi


def test_invio_installa_quello_che_manca(terminale):
    _programma(S.cartella_strumenti() / "trivy", "trivy")
    _, installate = terminale("")
    assert I.main(["--avvio"]) == 0 and installate == [["bandit", "semgrep", "nmap"]]


def test_il_no_si_ricorda_all_avvio_ma_non_a_mano(terminale):
    chieste, installate = terminale("n")
    assert I.main(["--avvio"]) == 0 and len(chieste) == 1 and installate == []
    assert I.main(["--avvio"]) == 0 and len(chieste) == 1            # non richiede
    terminale("s")
    assert I.main([]) == 0 and len(installate) == 1 and I.rifiutati() == set()


def test_senza_risposta_non_si_ricorda_niente(terminale):
    _, installate = terminale(None)
    assert I.main(["--avvio"]) == 0 and installate == [] and I.rifiutati() == set()


def test_senza_terminale_l_avvio_tace(terminale, monkeypatch, capsys):
    chieste, installate = terminale("")
    monkeypatch.setattr(I.sys.stdin, "isatty", lambda: False, raising=False)
    assert I.main(["--avvio"]) == 0 and chieste == installate == [] and capsys.readouterr().out == ""


@pytest.mark.parametrize("contenuto", ["{", '{"a": 1}', '["altro"]'])
def test_file_dei_rifiuti_guasto_non_conta(contenuto):
    S.cartella_strumenti().mkdir(parents=True)
    I._file_risposta().write_text(contenuto, encoding="utf-8")
    assert I.rifiutati() == set()


def test_uno_che_fallisce_non_ferma_gli_altri_ne_l_avvio(monkeypatch, capsys):
    def ko(*a):
        raise I.ErroreInstallazione("annullato")
    monkeypatch.setattr(I, "installa_python", ko)
    monkeypatch.setattr(I, "installa_nmap", ko)
    monkeypatch.setattr(I, "installa_trivy", lambda: _programma(S.cartella_strumenti() / "trivy", "trivy"))
    archivio = []
    monkeypatch.setattr(I, "scarica_archivio_trivy", archivio.append)
    assert I.main(["--si", "--avvio"]) == 0
    out = capsys.readouterr().out
    assert "✓ trivy" in out and "✗ nmap: annullato" in out and "✗ semgrep: annullato" in out and len(archivio) == 1
    assert I.main(["--si"]) == 1


def test_installato_ma_introvabile_si_dice(monkeypatch):
    monkeypatch.setattr(I, "installa_nmap", lambda: None)
    assert "non si trova" in I.installa(["nmap"])["nmap"]


def test_nmap_su_windows_il_percorso_non_entra_nel_comando(monkeypatch, tmp_path):
    lanci = []
    setup = tmp_path / "Nome d'utente & altro" / "nmap-setup.exe"
    monkeypatch.setattr(I.platform, "system", lambda: "Windows")
    monkeypatch.setattr(I, "scarica", lambda u, s, d: _programma(setup.parent, "nmap-setup") and setup)
    monkeypatch.setattr(I.subprocess, "run", lambda c, **k: lanci.append((c, k)) or type("P", (), {"returncode": 0}))
    I.installa_nmap()
    comando, kw = lanci[0]
    assert str(setup) not in " ".join(comando) and kw["env"]["VERICE_SETUP"] == str(setup) and "shell" not in kw
    assert "-Verb RunAs" in comando[-1] and not setup.exists()


def test_i_lanciatori_chiamano_l_installatore_prima_dell_app():
    bat = (RADICE / "avvia_verice.bat").read_text(encoding="ascii")
    sh = (RADICE / "avvia_verice.sh").read_text(encoding="utf-8")
    assert bat.index('installa_strumenti.py" --avvio') < bat.index("-m verice %*")
    assert sh.index("installa_strumenti.py --avvio || true") < sh.index("exec ../.venv/bin/python -m verice")


def test_l_app_non_importa_l_installatore():
    """L'app non esce in rete per gli strumenti: lo fa solo lo script."""
    for p in (RADICE / "src" / "verice").rglob("*.py"):
        assert "import installa_strumenti" not in p.read_text(encoding="utf-8"), p
    assert json.dumps(S.STRUMENTI)
