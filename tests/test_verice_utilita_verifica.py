"""utilita_verifica.py: i controlli comuni a nucleo e vestiti, e la direzione delle dipendenze."""
import ast
import subprocess
import sys
from pathlib import Path

from verice import documenti_mirati, utilita_verifica as UV
from verice.vestiti.codice import codice
from verice.vestiti.vuln_scanner import motore_scan as MS

SRC = Path(__file__).resolve().parents[1] / "src"
NUCLEO = sorted(p for p in (SRC / "verice").glob("*.py"))


def _vestiti_importati(percorso: Path) -> list[str]:
    """Gli import di un vestito preciso, anche dentro una funzione. `from . import vestiti` (il registro,
    che li carica dal manifest) è ammesso."""
    out = []
    for n in ast.walk(ast.parse(percorso.read_text(encoding="utf-8"))):
        nomi = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
        out += [f"{percorso.name}:{n.lineno}: {m}" for m in nomi
                if (m.removeprefix("verice.") + ".").startswith("vestiti.") and m.removeprefix("verice.") != "vestiti"]
    return out


def test_il_nucleo_non_importa_nessun_vestito():
    assert len(NUCLEO) > 15
    assert [x for p in NUCLEO for x in _vestiti_importati(p)] == []


def test_il_controllo_sulle_dipendenze_vede_anche_gli_import_dentro_le_funzioni(tmp_path):
    p = tmp_path / "x.py"
    p.write_text("from . import vestiti\ndef f():\n    from .vestiti.codice.codice import a\n"
                 "import verice.vestiti.grc\n", encoding="utf-8")
    assert len(_vestiti_importati(p)) == 2


def test_calibrazione_e_documenti_mirati_non_caricano_vestiti():
    """In un processo pulito: nessun vestito finisce in memoria, nemmeno per via indiretta."""
    codice_prova = ("import sys; sys.path.insert(0, sys.argv[1]); import verice.calibrazione as c, verice.documenti_mirati as d; "
                    "c.valuta_codice('def unisci_intervalli(x):\\n    pass'); d.igiene_segreti('niente'); "
                    "print([m for m in sys.modules if m.startswith('verice.vestiti')])")
    p = subprocess.run([sys.executable, "-c", codice_prova, str(SRC)], capture_output=True, text=True, timeout=60)
    assert p.stdout.strip() == "[]", p.stderr


def test_i_vestiti_espongono_gli_stessi_oggetti_del_nucleo():
    assert codice.funzioni_stub is UV.funzioni_stub and codice.e_stub is UV.e_stub
    for nome in ("Libreria", "carica_regole", "valida_regole", "ErroreRegole", "CATEGORIE", "SEVERITA", "CONTROLLI"):
        assert getattr(MS, nome) is getattr(UV, nome), nome


def test_le_regole_stanno_nel_nucleo_e_mascherano_come_prima():
    assert UV.PERCORSO_REGOLE.parent == SRC / "verice" and UV.PERCORSO_REGOLE.is_file()
    chiave = "AKIA" + "FINTOFINTOFINTO1"
    assert documenti_mirati.igiene_segreti(f"usa {chiave} qui") == ("usa AKIA…[nascosto] qui", 1)
