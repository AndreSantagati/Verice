"""
Allegati rapidi per Chat e vestiti chat: validazione sicura, estrazione testo stateless e
composizione del messaggio per il modello.

- Zero dipendenze obbligatorie oltre la libreria standard; PDF (`.pdf`) e Word (`.docx`)
  usano in modo opzionale le librerie eventualmente già presenti nella `.venv` (`pypdf`,
  `PyPDF2`, `fitz`, `python-docx`), con messaggio chiaro se assenti o se il PDF è una scansione.
- Nessun file temporaneo su disco: tutta l'estrazione avviene in memoria (`io.BytesIO`).
- Immagini (PNG, JPEG, WEBP) solo in Chat, per i modelli che vedono: si controllano i magic bytes
  veri, niente librerie d'immagine; al modello va il base64, all'archivio solo nome, tipo e byte.
"""
import base64
import binascii
import io
import os
import re
import unicodedata

from . import figure_doc, tabelle_doc

ESTENSIONI_TESTO = frozenset({
    ".txt", ".md", ".markdown", ".py", ".js", ".ts", ".jsx", ".tsx", ".json", ".csv", ".log",
    ".xml", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".toml", ".html", ".css",
    ".sh", ".bat", ".sql", ".nmap", ".out",
})
ESTENSIONI_DOCUMENTI = frozenset({".pdf", ".docx", ".xlsx"})
ESTENSIONI_AMMESSE = ESTENSIONI_TESTO | ESTENSIONI_DOCUMENTI

LINGUE_CODICE = {
    ".py": "python", ".js": "javascript", ".ts": "typescript", ".jsx": "jsx", ".tsx": "tsx",
    ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".ini": "ini", ".cfg": "conf", ".conf": "conf",
    ".toml": "toml", ".html": "html", ".css": "css", ".xml": "xml", ".sh": "bash", ".bat": "bat",
    ".sql": "sql",
}

MAX_ALLEGATI = 3
MAX_BYTE_TESTO = 2 * 1024 * 1024
MAX_BYTE_DOCUMENTO = 10 * 1024 * 1024
MAX_CARATTERI_ALLEGATO = 60_000
MAX_CARATTERI_TOTALI = 100_000
MAX_NOME = 120
BYTE_CONTROLLO_BINARIO = 8192

_NOME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_RISERVATI_WINDOWS = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                      *(f"LPT{i}" for i in range(1, 10))}


class ErroreAllegato(ValueError):
    """Allegato non valido o non leggibile: il messaggio è pronto per l'utente."""

    def __init__(self, messaggio: str, stato_http: int = 400):
        super().__init__(messaggio)
        self.stato_http = stato_http


def _pulisci_nome(nome: str) -> tuple[str, str, str]:
    """(nome ripulito, radice, estensione minuscola): niente percorsi, controlli o caratteri strani."""
    if not isinstance(nome, str) or not nome.strip():
        raise ErroreAllegato("Allegato senza nome.")
    base = nome.replace("\\", "/").rsplit("/", 1)[-1].strip()
    base = re.sub(r"[\x00-\x1f\x7f]", "", base)
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base).lstrip("._-")
    while ".." in base:
        base = base.replace("..", ".")
    base = base.lstrip("._-")
    radice, estensione = os.path.splitext(base)
    if not base or len(base) > MAX_NOME or not _NOME.fullmatch(base) or not radice:
        raise ErroreAllegato(f"Nome di file non valido: {nome[:60]!r}.")
    if radice.split(".")[0].upper() in _RISERVATI_WINDOWS:
        base = "_" + base
    return base, radice, estensione.lower()


def nome_sicuro(nome: str) -> str:
    """Sanitizza il nome di un allegato e ne verifica l'estensione ammessa."""
    base, _, est = _pulisci_nome(nome)
    if est not in ESTENSIONI_AMMESSE:
        raise ErroreAllegato(
            f"Tipo di file non supportato ({est or 'senza estensione'}): sono ammessi solo file "
            f"testuali, codice, log, PDF, Word (.docx) ed Excel (.xlsx)."
        )
    return base


def _decodifica_testo(nome: str, dati: bytes) -> str:
    campione = dati[:BYTE_CONTROLLO_BINARIO]
    if b"\x00" in campione:
        raise ErroreAllegato(f"{nome} sembra un file binario, non testo leggibile.")
    if campione:
        controllo = sum(1 for b in campione if b < 32 and b not in (9, 10, 12, 13))
        if controllo / len(campione) > 0.10:
            raise ErroreAllegato(f"{nome} sembra un file binario, non testo leggibile.")
    for codifica in ("utf-8-sig", "cp1252"):
        try:
            testo = dati.decode(codifica)
            break
        except UnicodeDecodeError:
            continue
    else:
        testo = dati.decode("utf-8-sig", errors="replace")
    return testo.replace("\r\n", "\n").replace("\r", "\n")


PDF_PROTETTO = "Questo PDF è protetto da password e non può essere letto."
PDF_SENZA_DECIFRATURA = ("Questo PDF è cifrato e manca il componente per aprirlo: aggiorna l'installazione di "
                         "Verice (rilanciala, oppure installa i requisiti) e riprova.")


def _errori_pdf(mod_nome: str) -> tuple[tuple, tuple]:
    """(errori di componente mancante, errori di password) del modulo, se li ha: pypdf e PyPDF2 li tengono
    in `<modulo>.errors`."""
    try:
        e = __import__(f"{mod_nome}.errors", fromlist=["errors"])
    except Exception:  # noqa: BLE001 — modulo senza `errors` (versioni vecchie, sostituti): niente casi speciali
        return (), ()
    dipendenza = tuple(x for x in (getattr(e, "DependencyError", None),) if x)
    password = tuple(x for x in (getattr(e, "FileNotDecryptedError", None), getattr(e, "WrongPasswordError", None)) if x)
    return dipendenza, password


def pagine_pypdf(mod, nome: str, dati: bytes) -> list[str]:
    """Il testo di ogni pagina con pypdf (o PyPDF2), anche dei PDF cifrati con la sola password del
    proprietario: molte norme pubblicate sono cifrate (spesso AES) solo per impedire le modifiche, e si
    aprono con la password utente vuota. Con una password vera, o senza il componente di decifratura
    (`cryptography`), un messaggio comprensibile invece del nome dell'eccezione."""
    dipendenza, password = _errori_pdf(getattr(mod, "__name__", "pypdf"))
    try:
        lettore = mod.PdfReader(io.BytesIO(dati))
        if getattr(lettore, "is_encrypted", False):
            try:
                aperto = lettore.decrypt("")
            except dipendenza or ():
                raise ErroreAllegato(PDF_SENZA_DECIFRATURA) from None
            except ErroreAllegato:
                raise
            except Exception:  # noqa: BLE001 — cifratura non supportata o PDF guasto: non si apre
                raise ErroreAllegato(PDF_PROTETTO) from None
            if not aperto:              # PasswordType.NOT_DECRYPTED (0): serve una password vera
                raise ErroreAllegato(PDF_PROTETTO)
        return [(p.extract_text() or "").strip() for p in lettore.pages]
    except ErroreAllegato:
        raise
    except dipendenza or () as e:
        raise ErroreAllegato(PDF_SENZA_DECIFRATURA) from e
    except password or () as e:
        raise ErroreAllegato(PDF_PROTETTO) from e
    except Exception as e:  # noqa: BLE001 — PDF corrotto
        raise ErroreAllegato(f"Impossibile leggere il PDF «{nome}»: {type(e).__name__}.") from e


def quota_illeggibile(testo: str) -> float:
    """Quota di caratteri senza significato: il PDF mostra il testo ma non dice a quali lettere corrispondono i segni.

    Nei PDF comuni resta sotto lo 0,5% della pagina (pallini degli elenchi, simboli)."""
    segni = "".join(re.sub(r"\(cid:\d+\)", "\ufffd", testo).split())    # «(cid:12)»: come lo scrivono alcuni lettori
    if not segni:
        return 0.0
    return sum(c == "\ufffd" or unicodedata.category(c) in ("Co", "Cn", "Cc") for c in segni) / len(segni)


SOGLIA_ILLEGGIBILE = 0.05


def _estrai_pdf(nome: str, dati: bytes, *, numera_pagine: bool = False) -> str:
    pagine = None
    for mod_nome in ("pypdf", "PyPDF2"):
        try:
            mod = __import__(mod_nome)
        except ImportError:
            continue
        pagine = pagine_pypdf(mod, nome, dati)
        break
    if pagine is None:
        try:
            fitz = __import__("fitz")
        except ImportError:
            raise ErroreAllegato(
                "Per leggere file PDF installa il supporto documenti (pypdf oppure PyMuPDF)."
            ) from None
        try:
            with fitz.open(stream=dati, filetype="pdf") as doc:
                pagine = [(p.get_text() or "").strip() for p in doc]
        except Exception as e:  # noqa: BLE001
            raise ErroreAllegato(f"Impossibile leggere il PDF «{nome}»: {type(e).__name__}.") from e
    if numera_pagine:
        blocchi = [f"[Pagina {i}]\n{p}" for i, p in enumerate(pagine, 1) if p]
    else:
        blocchi = [p for p in pagine if p]
    testo = "\n\n".join(blocchi).strip()
    if not testo:
        raise ErroreAllegato(
            f"Nessun testo trovato in «{nome}»: il PDF sembra una scansione o contiene solo immagini."
        )
    return testo


def _estrai_docx(nome: str, dati: bytes) -> str:
    try:
        docx = __import__("docx")
    except ImportError:
        raise ErroreAllegato(
            "Per leggere file Word (.docx) installa il supporto documenti (python-docx)."
        ) from None
    try:
        doc = docx.Document(io.BytesIO(dati))
    except Exception as e:  # noqa: BLE001
        raise ErroreAllegato(f"Impossibile leggere il file Word «{nome}»: {type(e).__name__}.") from e
    parti = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    for tab in doc.tables:
        for riga in tab.rows:
            celle = [c.text.strip().replace("\n", " ") for c in riga.cells]
            if any(celle):
                parti.append(" | ".join(celle))
    testo = "\n".join(parti).strip()
    if not testo:
        raise ErroreAllegato(f"Nessun testo leggibile trovato in «{nome}».")
    return testo


def _taglia(testo: str, massimo: int) -> tuple[str, bool]:
    if len(testo) <= massimo:
        return testo, False
    return testo[:massimo], True


def _rileva_avvisi_figure(nome: str, est: str, dati: bytes) -> tuple[int, list[str]]:
    """Rilevamento deterministico (zero Vision, zero rendering) delle immagini/figure non lette."""
    if est not in (".docx", ".pdf"):
        return 0, []
    try:
        rilev = (
            figure_doc.rileva_figure_docx(nome, dati)
            if est == ".docx"
            else figure_doc.rileva_figure_pdf(nome, dati, renderizza_scansioni=False)
        )
    except Exception:  # noqa: BLE001 — mai bloccare l'estrazione del testo per un errore sul media
        return 0, []
    n_fig = int(rilev.get("figure_rilevate") or 0)
    pag_fig = sorted({int(p) for p in (rilev.get("pagine_con_figure") or ()) if isinstance(p, int)})
    pag_scan = sorted({int(p) for p in (rilev.get("pagine_scansionate") or ()) if isinstance(p, int)})
    avvisi: list[str] = []
    if n_fig > 0:
        dettaglio_pag = f" (pag. {', '.join(str(p) for p in pag_fig[:8])})" if pag_fig else ""
        if n_fig == 1:
            avvisi.append(f"«{nome}»: rilevata 1 immagine non letta{dettaglio_pag}.")
        else:
            avvisi.append(f"«{nome}»: rilevate {n_fig} immagini non lette{dettaglio_pag}.")
    if pag_scan:
        pags = ", ".join(str(p) for p in pag_scan[:8])
        avvisi.append(
            f"«{nome}»: rilevate pagine scansionate o a bassa densità di testo (pag. {pags})."
        )
    return n_fig, avvisi


def _estrai_xlsx(nome: str, dati: bytes) -> tuple[str, list[dict]]:
    try:
        return tabelle_doc.estrai_xlsx_strutturato(nome, dati)
    except tabelle_doc.ErroreTabella as e:
        raise ErroreAllegato(str(e)) from e


def estrai_allegato(
    nome: str,
    dati: bytes,
    *,
    max_caratteri: int | None = MAX_CARATTERI_ALLEGATO,
    max_byte_testo: int = MAX_BYTE_TESTO,
    max_byte_documento: int = MAX_BYTE_DOCUMENTO,
    numera_pagine: bool = False,
    includi_struttura: bool = False,
) -> dict:
    """Valida ed estrae il testo da `dati` in memoria. Solleva `ErroreAllegato` se non valido."""
    sicuro = nome_sicuro(nome)
    est = os.path.splitext(sicuro)[1].lower()
    limite_byte = max_byte_documento if est in ESTENSIONI_DOCUMENTI else max_byte_testo
    if len(dati) > limite_byte:
        raise ErroreAllegato(
            f"«{sicuro}» supera il limite massimo di {limite_byte // (1024 * 1024)} MB.",
            stato_http=413,
        )
    tabelle: list[dict] = []
    if est == ".xlsx":
        testo, tabelle = _estrai_xlsx(sicuro, dati)
    elif est == ".pdf":
        if includi_struttura:
            try:
                testo, tabelle = tabelle_doc.estrai_pdf_strutturato(
                    sicuro, dati, numera_pagine=numera_pagine
                )
            except tabelle_doc.ErroreTabella as e:
                raise ErroreAllegato(str(e)) from e
        else:
            testo = _estrai_pdf(sicuro, dati, numera_pagine=numera_pagine)
    elif est == ".docx":
        if includi_struttura:
            try:
                testo, tabelle = tabelle_doc.estrai_docx_strutturato(sicuro, dati)
            except tabelle_doc.ErroreTabella as e:
                raise ErroreAllegato(str(e)) from e
        else:
            testo = _estrai_docx(sicuro, dati)
    else:
        testo = _decodifica_testo(sicuro, dati)
        if includi_struttura and est == ".csv":
            testo_csv, tabs_csv = tabelle_doc.estrai_csv_strutturato(sicuro, testo)
            if tabs_csv:
                testo, tabelle = testo_csv, tabs_csv
    if max_caratteri is not None:
        testo, troncato = _taglia(testo, max_caratteri)
    else:
        troncato = False
    avviso = (
        f"«{sicuro}» è molto lungo ed è stato tagliato ai primi "
        f"{max_caratteri:,} caratteri.".replace(",", ".")
        if troncato and max_caratteri is not None else ""
    )
    risultato = {
        "nome": sicuro,
        "estensione": est,
        "testo": testo,
        "caratteri": len(testo),
        "troncato": troncato,
        "avviso": avviso,
    }
    if numera_pagine:
        risultato["pagine"] = len(re.findall(r"(?m)^\[Pagina \d+\]$", testo)) if est == ".pdf" else 0
    if includi_struttura:
        risultato["tabelle"] = tabelle
        avvisi_cop: list[str] = []
        for tab in tabelle:
            for av in tab.get("avvisi_copertura") or ():
                if av and av not in avvisi_cop:
                    avvisi_cop.append(av)
        n_fig, avvisi_fig = _rileva_avvisi_figure(sicuro, est, dati)
        if est == ".pdf":
            parti = re.split(r"(?m)^\[Pagina (\d+)\]$", testo)
            illeggibili = [n for n, t in zip(parti[1::2], parti[2::2]) if quota_illeggibile(t) > SOGLIA_ILLEGGIBILE]
            if illeggibili:
                avvisi_fig.append(f"«{sicuro}»: il testo di alcune pagine non si può decifrare "
                                  f"(pag. {', '.join(illeggibili[:8])}).")
        for av in avvisi_fig:
            if av and av not in avvisi_cop:
                avvisi_cop.append(av)
        if avviso and avviso not in avvisi_cop:
            avvisi_cop.append(avviso)
        risultato["figure_rilevate"] = n_fig
        risultato["avvisi_copertura"] = avvisi_cop
    return risultato


def _recinto(testo: str, lingua: str) -> str:
    piu_lunga = max((len(m) for m in re.findall(r"`+", testo)), default=0)
    f = "`" * max(3, piu_lunga + 1)
    return f"{f}{lingua}\n{testo}\n{f}"


def prepara_allegati(allegati: list[dict], testo_utente: str = "") -> tuple[str, list[dict], list[str]]:
    """Ricontrolla limiti lato server e compone `(testo_effettivo, metadati_leggeri, avvisi)`."""
    if len(allegati) > MAX_ALLEGATI:
        raise ErroreAllegato(f"Puoi allegare al massimo {MAX_ALLEGATI} file per messaggio.")
    blocchi, meta, avvisi, rimasti = [], [], [], MAX_CARATTERI_TOTALI
    for voce in allegati:
        if not isinstance(voce, dict):
            raise ErroreAllegato("Formato allegato non valido.")
        sicuro = nome_sicuro(voce.get("nome", ""))
        est = os.path.splitext(sicuro)[1].lower()
        testo = voce.get("testo")
        if not isinstance(testo, str):
            raise ErroreAllegato(f"Contenuto non testuale per «{sicuro}».")
        if "\x00" in testo:
            raise ErroreAllegato(f"«{sicuro}» contiene dati binari non ammessi.")
        testo = testo.replace("\r\n", "\n").replace("\r", "\n")
        troncato = bool(voce.get("troncato"))
        testo, tagliato_singolo = _taglia(testo, MAX_CARATTERI_ALLEGATO)
        testo, tagliato_totale = _taglia(testo, max(0, rimasti))
        rimasti = max(0, rimasti - len(testo))
        if tagliato_singolo or tagliato_totale or troncato:
            troncato = True
            msg = (
                f"Gli allegati superano il limite per singolo messaggio: «{sicuro}» è stato tagliato."
                if tagliato_totale else
                f"«{sicuro}» è molto lungo ed è stato tagliato ai primi "
                f"{MAX_CARATTERI_ALLEGATO:,} caratteri.".replace(",", ".")
            )
            if msg not in avvisi:
                avvisi.append(msg)
        avvisi_voce = voce.get("avvisi_copertura")
        if isinstance(avvisi_voce, list):
            for av_c in avvisi_voce[:10]:
                if isinstance(av_c, str):
                    pulito = av_c.replace("\x00", "").strip()[:300]
                    if pulito and pulito not in avvisi:
                        avvisi.append(pulito)
        else:
            for m_cop in re.finditer(r"(?m)^>\s*⚠\s*Copertura:\s*(.+)$", testo):
                pulito = m_cop.group(1).strip()[:300]
                if pulito and pulito not in avvisi:
                    avvisi.append(pulito)
        if est in LINGUE_CODICE:
            blocchi.append(_recinto(testo, f"{LINGUE_CODICE[est]} file={sicuro}"))
        else:
            blocchi.append(f"--- File allegato: {sicuro} ---\n{testo}\n--- Fine file: {sicuro} ---")
        meta.append({"nome": sicuro, "estensione": est, "caratteri": len(testo), "troncato": troncato})
    domanda = (testo_utente or "").strip()
    parti = [*blocchi, *([domanda] if domanda else [])]
    return "\n\n".join(parti), meta, avvisi


# ── Immagini per i modelli vision (solo Chat) ─────────────────────────────────

MAX_IMMAGINI = 4
MAX_BYTE_IMMAGINE = 8 * 1024 * 1024
# Estensione → tipo. Il tipo vero lo decidono i primi byte: estensione e MIME dichiarati devono combaciare.
ESTENSIONI_IMMAGINE = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_MIME_IMMAGINE = {"image/png": "image/png", "image/jpeg": "image/jpeg", "image/jpg": "image/jpeg",
                  "image/pjpeg": "image/jpeg", "image/webp": "image/webp"}
_SOLO_IMMAGINI = "Sono ammesse solo immagini PNG, JPEG o WEBP."


def tipo_da_magic(dati: bytes) -> str | None:
    """Il tipo dell'immagine dai primi byte, o None: PNG `\\x89PNG\\r\\n\\x1a\\n`, JPEG `\\xff\\xd8\\xff`,
    WEBP `RIFF????WEBP`."""
    if dati.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if dati.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(dati) >= 12 and dati[:4] == b"RIFF" and dati[8:12] == b"WEBP":
        return "image/webp"
    return None


def valida_immagine(voce: dict) -> dict:
    """Controlla un'immagine {"nome", "mime"?, "contenuto_b64"}: estensione, MIME dichiarato e magic bytes
    devono dire lo stesso tipo; base64 valido; al più MAX_BYTE_IMMAGINE byte decodificati.
    {"nome", "mime", "byte", "base64"} (base64 ricodificato pulito). Solleva ErroreAllegato."""
    if not isinstance(voce, dict):
        raise ErroreAllegato("Formato immagine non valido.")
    sicuro, _, est = _pulisci_nome(voce.get("nome", ""))
    if est not in ESTENSIONI_IMMAGINE:
        raise ErroreAllegato(f"«{sicuro}»: {_SOLO_IMMAGINI}")
    contenuto = voce.get("contenuto_b64")
    if not isinstance(contenuto, str):
        raise ErroreAllegato(f"«{sicuro}»: contenuto mancante.")
    # Prima della decodifica: niente lavoro su stringhe enormi.
    if len(contenuto) > (MAX_BYTE_IMMAGINE // 3 + 1) * 4 + 4:
        raise ErroreAllegato(f"«{sicuro}» supera il limite di {MAX_BYTE_IMMAGINE // (1024 * 1024)} MB per immagine.",
                             stato_http=413)
    try:
        dati = base64.b64decode(contenuto, validate=True)
    except (binascii.Error, ValueError):
        raise ErroreAllegato(f"«{sicuro}»: contenuto non valido (base64).") from None
    if len(dati) > MAX_BYTE_IMMAGINE:
        raise ErroreAllegato(f"«{sicuro}» supera il limite di {MAX_BYTE_IMMAGINE // (1024 * 1024)} MB per immagine.",
                             stato_http=413)
    vero = tipo_da_magic(dati)
    if vero is None:
        raise ErroreAllegato(f"«{sicuro}» non è un'immagine PNG, JPEG o WEBP valida.")
    dichiarato = voce.get("mime")
    if dichiarato not in (None, ""):
        if not isinstance(dichiarato, str) or dichiarato.lower() not in _MIME_IMMAGINE:
            raise ErroreAllegato(f"«{sicuro}»: {_SOLO_IMMAGINI}")
        if _MIME_IMMAGINE[dichiarato.lower()] != vero:
            raise ErroreAllegato(f"«{sicuro}»: il tipo dichiarato non corrisponde al contenuto del file.")
    if ESTENSIONI_IMMAGINE[est] != vero:
        raise ErroreAllegato(f"«{sicuro}»: l'estensione non corrisponde al contenuto del file.")
    return {"nome": sicuro, "mime": vero, "byte": len(dati), "base64": base64.b64encode(dati).decode("ascii")}


def prepara_immagini(immagini: list[dict]) -> tuple[list[dict], list[dict]]:
    """(per il motore [{"mime", "base64"}], metadati leggeri per l'archivio [{"nome", "mime", "byte"}])."""
    if len(immagini) > MAX_IMMAGINI:
        raise ErroreAllegato(f"Puoi allegare al massimo {MAX_IMMAGINI} immagini per messaggio.")
    valide = [valida_immagine(v) for v in immagini]
    return ([{"mime": v["mime"], "base64": v["base64"]} for v in valide],
            [{"nome": v["nome"], "mime": v["mime"], "byte": v["byte"]} for v in valide])
