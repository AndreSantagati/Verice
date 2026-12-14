"""Verice: PDF cifrati (AES) negli allegati e nei documenti dei rapporti.

Molte norme pubblicate sono cifrate solo per impedire le modifiche (password del proprietario, password
utente vuota): si devono leggere. Con una password vera, o senza il componente di decifratura, il
messaggio dev'essere comprensibile e non il nome di un'eccezione. Offline: i PDF li crea pypdf qui."""
import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

pypdf = pytest.importorskip("pypdf")
pytest.importorskip("cryptography")

from verice import allegati  # noqa: E402
from verice.vestiti.grc import rapporto as RP  # noqa: E402

RADICE = Path(__file__).resolve().parents[1]
TESTO = "Procedura fittizia PF-1: la fase uno identifica i beni da proteggere."
GERGO = ("dependencyerror", "filenotdecryptederror", "wrongpassworderror", "pdfreaderror", "traceback", "aes")


def _pdf_in_chiaro(righe=(TESTO,)) -> bytes:
    """Un PDF minimo con testo vero (Helvetica, solo ASCII)."""
    flusso = "BT /F1 11 Tf 50 750 Td 14 TL " + " ".join(f"({r}) Tj T*" for r in righe) + " ET"
    ogg = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [4 0 R] /Count 1 >>",
           "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
           "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
           "/Contents 5 0 R >>",
           f"<< /Length {len(flusso)} >>\nstream\n{flusso}\nendstream"]
    out, pos = b"%PDF-1.4\n", []
    for k, o in enumerate(ogg, 1):
        pos.append(len(out))
        out += f"{k} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    return out + (f"xref\n0 {len(ogg) + 1}\n0000000000 65535 f \n" + "".join(f"{p:010d} 00000 n \n" for p in pos)
                  + f"trailer\n<< /Size {len(ogg) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n").encode()


def _cifrato(utente: str, algoritmo: str = "AES-256") -> bytes:
    w = pypdf.PdfWriter(clone_from=pypdf.PdfReader(io.BytesIO(_pdf_in_chiaro())))
    w.encrypt(user_password=utente, owner_password="proprietario-fittizio", algorithm=algoritmo)
    buf = io.BytesIO()
    w.write(buf)
    dati = buf.getvalue()
    assert pypdf.PdfReader(io.BytesIO(dati)).is_encrypted
    return dati


@pytest.mark.parametrize("algoritmo", ["AES-128", "AES-256"])
def test_pdf_aes_con_password_utente_vuota_si_legge(algoritmo):
    r = allegati.estrai_allegato("norma.pdf", _cifrato("", algoritmo), numera_pagine=True)
    assert r["testo"] == f"[Pagina 1]\n{TESTO}" and r["pagine"] == 1


def test_pdf_con_password_vera_errore_umano():
    with pytest.raises(allegati.ErroreAllegato) as e:
        allegati.estrai_allegato("norma.pdf", _cifrato("segreta"))
    assert str(e.value) == "Questo PDF è protetto da password e non può essere letto."


def test_componente_di_decifratura_mancante_messaggio_leggibile(monkeypatch):
    """Senza cryptography pypdf solleva DependencyError: si dice che cosa fare, senza nomi di eccezioni."""
    def decifra(self, password):
        raise pypdf.errors.DependencyError("cryptography>=3.1 is required for AES algorithm")
    monkeypatch.setattr(pypdf.PdfReader, "decrypt", decifra)
    with pytest.raises(allegati.ErroreAllegato) as e:
        allegati.estrai_allegato("norma.pdf", _cifrato(""))
    messaggio = str(e.value)
    assert messaggio == allegati.PDF_SENZA_DECIFRATURA and "Verice" in messaggio
    assert not any(g in messaggio.lower() for g in GERGO)


def test_dipendenza_mancante_anche_durante_l_estrazione(monkeypatch):
    def estrai(self, *a, **k):
        raise pypdf.errors.DependencyError("cryptography is required")
    monkeypatch.setattr(pypdf.PageObject, "extract_text", estrai)
    with pytest.raises(allegati.ErroreAllegato, match="manca il componente"):
        allegati.estrai_allegato("norma.pdf", _pdf_in_chiaro())


def test_pdf_in_chiaro_e_pdf_guasto_come_prima():
    assert allegati.estrai_allegato("chiaro.pdf", _pdf_in_chiaro())["testo"] == TESTO
    with pytest.raises(allegati.ErroreAllegato, match="Impossibile leggere il PDF «rotto.pdf»"):
        allegati.estrai_allegato("rotto.pdf", b"%PDF-1.4 non un pdf")


def test_documento_cifrato_di_un_rapporto_senza_docling(tmp_path, monkeypatch):
    """La conversione dei documenti del Rapporto di rischio (pypdf, quando manca docling) usa la stessa lettura."""
    monkeypatch.setattr(RP, "_con_docling", lambda *a, **k: None)
    aperto = tmp_path / "norma.pdf"
    aperto.write_bytes(_cifrato(""))
    assert RP.in_markdown(aperto) == (TESTO, "pypdf (senza struttura dei titoli)")
    chiuso = tmp_path / "chiusa.pdf"
    chiuso.write_bytes(_cifrato("segreta"))
    with pytest.raises(RP.ErroreRapporto, match="chiusa.pdf: Questo PDF è protetto da password"):
        RP.in_markdown(chiuso)


def test_requisiti_dello_studio_portano_la_decifratura():
    # requirements-verice.txt nella repo di sviluppo, requirements.txt nella repo pubblica
    requisiti = next(p for p in (RADICE / "requirements-verice.txt", RADICE / "requirements.txt") if p.is_file())
    righe = requisiti.read_text(encoding="utf-8").splitlines()
    assert "pypdf[crypto]>=5.0.0" in righe
