"""Rilevamento deterministico di immagini/figure (DOCX, PDF) e analisi Vision opt-in.

- 100% locale: zero chiamate di rete, zero telemetria.
- Il rilevamento delle figure è sempre attivo a costo quasi zero e segnala in modo onesto
  le immagini o pagine scansionate non ancora analizzate.
- L'analisi Vision è strettamente opt-in, usa cache atomica su disco per ``(sha256, modello)``,
  maschera eventuali segreti prima del salvataggio e marca ogni estratto con provenienza rigida
  ``[Figura IMG# ... — estratto visivo da verificare]``.
- L'eventuale rendering PDF tramite ``pdftoppm`` o ``mutool`` usa allowlist binaria stretta,
  ``shell=False``, ``argv`` chiuso, directory temporanea isolata e degradazione pulita se assente.
- Compatibile con Python 3.11+.
"""
import hashlib
import importlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from . import tabelle_doc as TD
from . import utilita_verifica as UV

MIN_BYTE_FIGURA = 2048
MAX_FIGURE_FILE = 40
MAX_BYTE_FIGURA = 10 * 1024 * 1024
MAX_PAGINE_RENDER = 6
TIMEOUT_RENDER_S = 15
SOGLIA_CARATTERI_PAGINA_SCANSIONATA = 40
RENDERER_ALLOWLIST = frozenset({"pdftoppm", "mutool"})

_ESTENSIONI_MEDIA = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}

_LIBRERIA_SICUREZZA: UV.Libreria | None = None


def _libreria_sicurezza() -> UV.Libreria:
    global _LIBRERIA_SICUREZZA
    if _LIBRERIA_SICUREZZA is None:
        _LIBRERIA_SICUREZZA = UV.Libreria(UV.carica_regole())
    return _LIBRERIA_SICUREZZA


def _maschera_testo(testo: str, segreti=()) -> str:
    out = testo or ""
    for s in sorted({x for x in (segreti or ()) if isinstance(x, str) and x.strip()}, key=len, reverse=True):
        out = out.replace(s, "[SEGRETO]")
    return _libreria_sicurezza().maschera(out)


def _mime_da_nome_o_byte(nome: str, dati: bytes) -> str:
    if dati.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if dati.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(dati) >= 12 and dati[:4] == b"RIFF" and dati[8:12] == b"WEBP":
        return "image/webp"
    est = os.path.splitext(nome or "")[1].lower()
    return _ESTENSIONI_MEDIA.get(est, "application/octet-stream")


def _avviso_figure_non_analizzate(
    n_figure: int,
    pagine: list[int],
    pagine_scansionate: list[int],
) -> list[str]:
    avvisi: list[str] = []
    if n_figure > 0:
        pag_uniche = sorted(set(pagine))
        dettaglio_pag = f" (pag. {', '.join(str(p) for p in pag_uniche[:8])})" if pag_uniche else ""
        plurale = "immagine/figura" if n_figure == 1 else "immagini/figure"
        avvisi.append(
            f"Trovate {n_figure} {plurale}{dettaglio_pag} non analizzate: "
            f"attiva l'analisi visiva con un modello vision locale per includerle."
        )
    if pagine_scansionate:
        pags = ", ".join(str(p) for p in sorted(set(pagine_scansionate))[:8])
        avvisi.append(
            f"Rilevate pagine scansionate o a bassa densità di testo (pag. {pags}): "
            f"valuta l'analisi visiva locale per non perdere grafici o tabelle in immagine."
        )
    return avvisi


def renderer_pdf_disponibile(renderer: str | None = None) -> tuple[bool, str | None, str | None]:
    """Verifica se un renderer PDF in allowlist (``pdftoppm`` o ``mutool``) è disponibile."""
    if renderer is not None:
        nome = Path(renderer).name
        if nome not in RENDERER_ALLOWLIST:
            raise ValueError(f"Renderer PDF non ammesso: {renderer!r} (ammessi: pdftoppm, mutool).")
        candidati = [nome]
    else:
        candidati = ["pdftoppm", "mutool"]
    for nome in candidati:
        percorso = shutil.which(nome)
        if percorso:
            return True, nome, percorso
    return False, None, None


# ---------- 1. Rilevamento deterministico DOCX e PDF ----------

def rileva_figure_docx(nome_file: str, dati: bytes) -> dict:
    """Rileva le immagini incorporate in ``word/media/*`` filtrando micro-icone e duplicati."""
    figure: list[dict] = []
    visti_sha: set[str] = set()
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(dati), "r")
    except zipfile.BadZipFile:
        return {
            "figure": [],
            "figure_rilevate": 0,
            "pagine_con_figure": [],
            "pagine_scansionate": [],
            "figure_analizzate": 0,
            "renderer_disponibile": renderer_pdf_disponibile()[0],
            "avvisi": [],
        }

    with zf_ctx as zf:
        TD.valida_zip_sicuro(zf)
        budget = [TD.MAX_BYTE_DECOMPRESSI_ZIP]
        for nome in sorted(zf.namelist()):
            if not nome.startswith("word/media/"):
                continue
            est = os.path.splitext(nome)[1].lower()
            if est not in _ESTENSIONI_MEDIA:
                continue
            if len(figure) >= MAX_FIGURE_FILE:
                break
            raw = TD.leggi_membro_zip_sicuro(zf, nome, budget_rimasto=budget)
            if len(raw) < MIN_BYTE_FIGURA or len(raw) > MAX_BYTE_FIGURA:
                continue
            digest = hashlib.sha256(raw).hexdigest()
            if digest in visti_sha:
                continue
            visti_sha.add(digest)
            fid = f"IMG{len(figure) + 1}"
            figure.append({
                "id": fid,
                "file": nome_file,
                "pagina": None,
                "nome_media": Path(nome).name,
                "mime": _mime_da_nome_o_byte(nome, raw),
                "byte": len(raw),
                "sha256": digest,
                "dati": raw,
                "origine": "estratto_visivo",
                "da_verificare": True,
            })

    avvisi = _avviso_figure_non_analizzate(len(figure), [], [])
    return {
        "figure": figure,
        "figure_rilevate": len(figure),
        "pagine_con_figure": [],
        "pagine_scansionate": [],
        "figure_analizzate": 0,
        "renderer_disponibile": renderer_pdf_disponibile()[0],
        "avvisi": avvisi,
    }


def renderizza_pagine_pdf(
    dati_pdf: bytes,
    pagine: list[int],
    *,
    renderer: str | None = None,
    dpi: int = 150,
    timeout: int = TIMEOUT_RENDER_S,
) -> dict:
    """Renderizza in PNG (in directory temporanea isolata) fino a ``MAX_PAGINE_RENDER`` pagine
    tramite ``pdftoppm`` o ``mutool`` con ``shell=False`` e allowlist binaria stretta."""
    disp, nome_tool, percorso_bin = renderer_pdf_disponibile(renderer)
    if not disp or not nome_tool or not percorso_bin:
        return {
            "renderer_disponibile": False,
            "renderer": None,
            "immagini": [],
            "avvisi": ["Renderer PDF locale (pdftoppm/mutool) non disponibile."],
        }

    dpi_sicuro = max(72, min(200, int(dpi)))
    pagine_valide = sorted({int(p) for p in pagine if isinstance(p, int) and p >= 1})[:MAX_PAGINE_RENDER]
    if not pagine_valide:
        return {"renderer_disponibile": True, "renderer": nome_tool, "immagini": [], "avvisi": []}

    immagini: list[dict] = []
    avvisi: list[str] = []
    with tempfile.TemporaryDirectory(prefix="verice_pdf_render_") as tmpdir:
        tmp = Path(tmpdir)
        in_pdf = tmp / "input.pdf"
        in_pdf.write_bytes(dati_pdf)
        for pag in pagine_valide:
            out_prefisso = tmp / f"pag_{pag}"
            if nome_tool == "pdftoppm":
                argv = [
                    percorso_bin,
                    "-png",
                    "-r", str(dpi_sicuro),
                    "-f", str(pag),
                    "-l", str(pag),
                    str(in_pdf),
                    str(out_prefisso),
                ]
            else:  # mutool
                argv = [
                    percorso_bin,
                    "draw",
                    "-F", "png",
                    "-r", str(dpi_sicuro),
                    "-o", str(tmp / f"pag_{pag}-1.png"),
                    str(in_pdf),
                    str(pag),
                ]
            try:
                esito = subprocess.run(
                    argv,
                    shell=False,
                    capture_output=True,
                    timeout=timeout,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                avvisi.append(f"Rendering pagina {pag} interrotto o scaduto.")
                continue
            if esito.returncode != 0:
                avvisi.append(f"Rendering pagina {pag} non riuscito (codice {esito.returncode}).")
                continue
            for png_path in sorted(tmp.glob(f"pag_{pag}*.png")):
                raw = png_path.read_bytes()
                if MIN_BYTE_FIGURA <= len(raw) <= MAX_BYTE_FIGURA:
                    immagini.append({
                        "pagina": pag,
                        "mime": "image/png",
                        "byte": len(raw),
                        "sha256": hashlib.sha256(raw).hexdigest(),
                        "dati": raw,
                    })
                    break
    return {
        "renderer_disponibile": True,
        "renderer": nome_tool,
        "immagini": immagini,
        "avvisi": avvisi,
    }


def rileva_figure_pdf(
    nome_file: str,
    dati: bytes,
    *,
    renderizza_scansioni: bool = False,
    renderer: str | None = None,
) -> dict:
    """Rileva immagini raster (``page.images``) e pagine scansionate/grafiche di un PDF."""
    figure: list[dict] = []
    visti_sha: set[str] = set()
    pagine_con_figure: list[int] = []
    pagine_scansionate: list[int] = []
    avvisi: list[str] = []

    mod_pdf = None
    for mod_nome in ("pypdf", "PyPDF2"):
        try:
            mod_pdf = importlib.import_module(mod_nome)
            break
        except ImportError:
            continue

    if mod_pdf is not None:
        try:
            lettore = mod_pdf.PdfReader(io.BytesIO(dati))
            if getattr(lettore, "is_encrypted", False):
                lettore.decrypt("")
            for num_pag, page in enumerate(lettore.pages, 1):
                try:
                    testo_p = (page.extract_text() or "").strip()
                except Exception:  # noqa: BLE001
                    testo_p = ""
                if len(testo_p) < SOGLIA_CARATTERI_PAGINA_SCANSIONATA:
                    pagine_scansionate.append(num_pag)
                imgs = ()
                try:
                    imgs = getattr(page, "images", ()) or ()
                except Exception:  # noqa: BLE001
                    imgs = ()
                for img in imgs:
                    if len(figure) >= MAX_FIGURE_FILE:
                        break
                    raw = getattr(img, "data", b"") or b""
                    if not isinstance(raw, (bytes, bytearray)):
                        continue
                    raw_b = bytes(raw)
                    if len(raw_b) < MIN_BYTE_FIGURA or len(raw_b) > MAX_BYTE_FIGURA:
                        continue
                    digest = hashlib.sha256(raw_b).hexdigest()
                    if digest in visti_sha:
                        continue
                    visti_sha.add(digest)
                    fid = f"IMG{len(figure) + 1}"
                    pagine_con_figure.append(num_pag)
                    figure.append({
                        "id": fid,
                        "file": nome_file,
                        "pagina": num_pag,
                        "nome_media": getattr(img, "name", f"pag{num_pag}_{fid}.png"),
                        "mime": _mime_da_nome_o_byte(getattr(img, "name", ""), raw_b),
                        "byte": len(raw_b),
                        "sha256": digest,
                        "dati": raw_b,
                        "origine": "estratto_visivo",
                        "da_verificare": True,
                    })
        except Exception:  # noqa: BLE001 — degradazione trasparente su PDF non ispezionabile
            pass

    disp_render = renderer_pdf_disponibile(renderer)[0] if renderer is None else False
    if renderizza_scansioni and pagine_scansionate:
        da_render = [p for p in pagine_scansionate if p not in pagine_con_figure]
        if da_render:
            res_r = renderizza_pagine_pdf(dati, da_render, renderer=renderer)
            disp_render = res_r["renderer_disponibile"]
            avvisi.extend(res_r["avvisi"])
            for img in res_r["immagini"]:
                if len(figure) >= MAX_FIGURE_FILE or img["sha256"] in visti_sha:
                    continue
                visti_sha.add(img["sha256"])
                fid = f"IMG{len(figure) + 1}"
                pagine_con_figure.append(img["pagina"])
                figure.append({
                    "id": fid,
                    "file": nome_file,
                    "pagina": img["pagina"],
                    "nome_media": f"pagina_{img['pagina']}.png",
                    "mime": img["mime"],
                    "byte": img["byte"],
                    "sha256": img["sha256"],
                    "dati": img["dati"],
                    "origine": "estratto_visivo",
                    "da_verificare": True,
                })

    avvisi.extend(_avviso_figure_non_analizzate(len(figure), pagine_con_figure, pagine_scansionate))
    return {
        "figure": figure,
        "figure_rilevate": len(figure),
        "pagine_con_figure": sorted(set(pagine_con_figure)),
        "pagine_scansionate": sorted(set(pagine_scansionate)),
        "figure_analizzate": 0,
        "renderer_disponibile": disp_render,
        "avvisi": avvisi,
    }


# ---------- 2. Analisi Vision opt-in con cache atomica e mascheramento ----------

def _scrivi_atomico(percorso: Path, testo: str) -> None:
    percorso.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=percorso.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(testo)
        os.replace(tmp, percorso)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _chiave_cache_vision(sha256_img: str, modello_vision: str) -> str:
    h_mod = hashlib.sha256((modello_vision or "vision").encode("utf-8")).hexdigest()[:10]
    return f"vision_{sha256_img[:20]}_{h_mod}.json"


def formatta_blocco_figura(voce: dict) -> str:
    """Formatta l'estratto visivo con marcatore di provenienza obbligatorio ``da verificare``."""
    parti = [f"Figura {voce['id']}"]
    if voce.get("pagina") is not None:
        parti.append(f"Pagina {voce['pagina']}")
    intestazione = "[" + " · ".join(parti) + " — estratto visivo da verificare]"
    return f"{intestazione}\n{voce.get('descrizione', '').strip()}"


def analizza_figure_con_vision(
    figure: list[dict],
    funzione_vision,
    cache_dir: str | Path | None = None,
    *,
    modello_vision: str = "vision-locale",
    segreti=(),
) -> dict:
    """Esegue l'analisi Vision opt-in sulle figure rilevate, con cache atomica su
    ``(sha256, modello_vision)`` e mascheramento obbligatorio dei segreti prima del salvataggio."""
    cartella = Path(cache_dir) if cache_dir is not None else None
    risultati: list[dict] = []
    blocchi: list[str] = []
    da_cache = 0
    nuove = 0

    for idx, fig in enumerate(figure or (), 1):
        fid = fig.get("id") or f"IMG{idx}"
        sha = fig.get("sha256") or hashlib.sha256(fig.get("dati") or b"").hexdigest()
        file_cache = (cartella / _chiave_cache_vision(sha, modello_vision)) if cartella else None

        descrizione = None
        usata_cache = False
        if file_cache is not None and file_cache.is_file():
            try:
                salvato = json.loads(file_cache.read_text(encoding="utf-8"))
                if (
                    isinstance(salvato, dict)
                    and salvato.get("sha256") == sha
                    and salvato.get("modello_vision") == modello_vision
                    and isinstance(salvato.get("descrizione"), str)
                ):
                    descrizione = _maschera_testo(salvato["descrizione"], segreti)
                    usata_cache = True
                    da_cache += 1
            except (OSError, ValueError):
                descrizione = None

        if descrizione is None:
            if funzione_vision is None:
                continue
            grezza = str(funzione_vision(fig) or "").strip()
            descrizione = _maschera_testo(grezza, segreti)
            nuove += 1
            if file_cache is not None:
                record_cache = {
                    "sha256": sha,
                    "modello_vision": modello_vision,
                    "byte": fig.get("byte", len(fig.get("dati") or b"")),
                    "mtime_ns": fig.get("mtime_ns"),
                    "origine": "estratto_visivo",
                    "da_verificare": True,
                    "descrizione": descrizione,
                }
                _scrivi_atomico(file_cache, json.dumps(record_cache, ensure_ascii=False, indent=1))

        voce = {
            "id": fid,
            "file": fig.get("file", ""),
            "pagina": fig.get("pagina"),
            "sha256": sha,
            "origine": "estratto_visivo",
            "da_verificare": True,
            "da_cache": usata_cache,
            "descrizione": descrizione,
        }
        voce["blocco_testo"] = formatta_blocco_figura(voce)
        risultati.append(voce)
        blocchi.append(voce["blocco_testo"])

    return {
        "risultati": risultati,
        "figure_analizzate": len(risultati),
        "da_cache": da_cache,
        "nuove": nuove,
        "testo": "\n\n".join(blocchi),
    }
