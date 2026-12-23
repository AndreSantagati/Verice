"""
Verice R3 — Torneo parallelo su prefisso condiviso, Fast-Path anti-regressione,
Fail-Before-Fix per patch multi-file e Recursive Self-Aggregation (1 round RSA).

Obiettivo R&D: alzare i modelli locali 4B-9B verso prestazioni frontier sfruttando:
1. Fast-Path greedy (T=0.0): evita regressioni e spreco di token quando il modello
   risolve già al primo colpo superando i controlli statici, i doctest e i test propri;
2. Fan-out parallelo su prefisso KV condiviso (`motori.chat_parallela`), tarato sulla
   fascia hardware (`hardware.regime_esecuzione`: K=6..8 su dGPU, K=1 su CPU);
3. Selezione di genitori complementari + 1 round di aggregazione evolutiva (RSA,
   arXiv:2509.26626) con gate di non-regressione deterministico;
4. Gate Fail-Before-Fix su repository multi-file (risolve l'accettazione prematura
   di patch incomplete osservata su Suite B quando `existing_tests` sono già verdi).

Solo libreria standard + moduli interni Verice.
"""
from __future__ import annotations

import ast
import re
import time
from typing import Callable

from ... import hardware, motori
from . import codice as C
from . import repo as R
from . import ttcv as TTCV

TEMPERATURE_TORNEO = (0.3, 0.5, 0.65, 0.75, 0.85, 0.9, 0.55, 0.8)

PROMPT_RSA_SINTESI = """Sei un ingegnere software senior. Hai davanti una richiesta e {n} soluzioni candidate parziali prodotte in parallelo, ciascuna con i test che ha superato e gli errori esatti incontrati.
Sintetizza UNA sola soluzione definitiva combinando le parti corrette dei candidati e correggendo tutti i fallimenti riportati.
Regole:
- Rispetta firme, tipi e casi limite della richiesta.
- Nessun segnaposto, pass vuoto o NotImplementedError.
- Restituisci due blocchi di codice Python completi:
```python file=soluzione.py
...
```
```python file=test_soluzione.py
...
```"""

PROMPT_RIPRODUTTORE = """Scrivi un test `unittest` minimo e autonomo (`test_riproduttore_verice.py`) che riproduce il bug o verifica il comportamento richiesto sul repository indicato.
Regole:
- Il test DEVE fallire sul codice originale (prima del fix) e passare dopo il fix corretto.
- Usa solo `unittest` e gli import reali dei moduli del repository.
- Non usare rete, file esterni o dipendenze terze.
- Rispondi con UN solo blocco:
```python file=test_riproduttore_verice.py
...
```"""

PROMPT_RSA_PATCH = """Sei un ingegnere software senior. Nessuna delle patch candidate ha superato tutti i test.
Esamina i migliori candidati parziali e gli errori deterministici dei test, quindi produci UNA patch definitiva nel formato CERCA/SOSTITUISCI (o FILE_COMPLETO se necessario) che corregga il bug e mantenga verdi tutti i test esistenti."""

_ERRORE_INFRA = re.compile(r"\b(?:SyntaxError|IndentationError|ImportError|ModuleNotFoundError)\b")


# ---------- Helper selezione complementare (RSA) ----------

def _passati_di(c: C.Candidato) -> set[str]:
    return {k for k, v in (c.esiti or {}).items() if v == "passato"}


def _falliti_di(c: C.Candidato) -> list[str]:
    return [k for k, v in (c.esiti or {}).items() if v != "passato"]


def _candidato_sano(c: C.Candidato) -> bool:
    return bool(c.codice and c.ast_ok and not c.errore_sicurezza and not C.e_stub(c.codice))


def seleziona_genitori_complementari(candidati: list[C.Candidato], *, max_genitori: int = 3) -> list[C.Candidato]:
    """Seleziona fino a `max_genitori` candidati validi (AST+sicurezza ok, non stub) che massimizzano
    l'unione dei test superati (copertura greedy) invece di prendere duplicati quasi identici."""
    validi = [c for c in candidati if _candidato_sano(c)]
    if not validi:
        return []
    ordinati = sorted(validi, key=C.merito, reverse=True)
    scelti = [ordinati[0]]
    coperti = _passati_di(ordinati[0])
    codici_visti = {(ordinati[0].codice or "").strip()}
    while len(scelti) < max_genitori:
        migliore = None
        guadagno_max = -1
        for c in ordinati[1:]:
            if c in scelti:
                continue
            cod = (c.codice or "").strip()
            if cod in codici_visti:
                continue
            nuovi = len(_passati_di(c) - coperti)
            if nuovi > guadagno_max:
                guadagno_max = nuovi
                migliore = c
        if migliore is None or (guadagno_max == 0 and len(scelti) >= 2):
            break
        scelti.append(migliore)
        coperti |= _passati_di(migliore)
        codici_visti.add((migliore.codice or "").strip())
    return scelti


def _tutti_test_verdi(c: C.Candidato, *, ha_doctest: bool) -> bool:
    if not _candidato_sano(c) or not c.esiti:
        return False
    if any(v != "passato" for v in c.esiti.values()):
        return False
    if ha_doctest:
        doctest_chiavi = [k for k in c.esiti if k.startswith(f"{C._MODULO_DOCTEST}.")]
        if not doctest_chiavi:
            return False
    return True


def _supera_fast_path(c: C.Candidato, *, ha_doctest: bool) -> bool:
    """True se il candidato greedy supera statico, sicurezza, doctest (se presenti) e tutti i suoi test."""
    return _tutti_test_verdi(c, ha_doctest=ha_doctest)


def _costruisci_candidato(indice: int, testo: str) -> C.Candidato:
    sol, tst, spieg = C.estrai_blocchi(testo or "")
    c = C.Candidato(indice=indice, codice=sol, test=tst, spiegazione=spieg)
    C._valuta_statico(c)
    return c


def _formatta_genitori_rsa(genitori: list[C.Candidato]) -> str:
    blocchi = []
    for idx, c in enumerate(genitori, 1):
        passati = sorted(_passati_di(c))
        falliti = _falliti_di(c)
        dettagli = C._dettagli_errori_riparazione(c, max_caratteri=900) if falliti else "nessuno"
        blocchi.append(
            f"### Candidato {idx} (passati={len(passati)}, falliti={len(falliti)})\n"
            f"```python\n{(c.codice or '').strip()[:2500]}\n```\n"
            f"Errori:\n{dettagli}"
        )
    return "\n\n".join(blocchi)


# ---------- Torneo R3 per sintesi singolo modulo (HumanEval+ / Suite A) ----------

def _esegui_locale_veloce(file: dict, moduli: list[str], timeout: int = 15) -> dict:
    return C._esegui_locale(file, moduli, timeout=timeout)


def torneo_sintesi(
    motore,
    modello: str,
    richiesta: str,
    *,
    hw: dict | None = None,
    k_parallelo: int | None = None,
    forza_torneo: bool = False,
    usa_rsa: bool = True,
    esegui: Callable | None = None,
    chiama: Callable | None = None,
    max_token: int = 2048,
    finestra: int | None = None,
    timeout: float = 180,
    seed_base: int = 3000,
) -> dict:
    """Sintesi R3 con Fast-Path anti-regressione → Fan-Out Parallelo su prefisso condiviso → 1-Round RSA.

    Restituisce un dizionario strutturato con `candidato`, `codice`, `test`, `verificato`,
    `percorso` (`fast_path` | `torneo_parallelo` | `rsa`), `candidati` e `telemetria`."""
    inizio = time.monotonic()
    fn_chat = chiama or motori.chat_completa
    fn_esegui = esegui or _esegui_locale_veloce
    regime = hardware.regime_esecuzione(hw or {"ram_gib": 16.0, "gpu": []})
    k = k_parallelo if k_parallelo is not None else max(1, min(8, regime["parallelo_consigliato"]))

    doctest_mod = C._estrai_test_doctest(richiesta)
    ha_doctest = bool(doctest_mod)
    file_extra = {f"{C._MODULO_DOCTEST}.py": doctest_mod} if doctest_mod else None
    moduli_extra = [C._MODULO_DOCTEST] if doctest_mod else None
    prefisso = motori.ordina_prefisso_canonico(C.PROMPT_SISTEMA, "", richiesta)

    chiamate_llm = 0
    token_generati = 0

    # Passo 0: Fast-Path greedy (T=0.0) — zero overhead se già corretto e verificato.
    kw_chat = {"temperatura": 0.0, "max_token": max_token, "timeout": timeout}
    if finestra is not None:
        kw_chat["finestra"] = finestra
    testo0, fine0 = fn_chat(motore, modello, prefisso, **kw_chat)
    chiamate_llm += 1
    token_generati += int((fine0 or {}).get("token_generati") or 0)
    c0 = _costruisci_candidato(0, testo0)
    if _candidato_sano(c0):
        C.valuta_incrociata([c0], esegui=fn_esegui, file_extra=file_extra, moduli_extra=moduli_extra)

    if not forza_torneo and _supera_fast_path(c0, ha_doctest=ha_doctest):
        return {
            "candidato": c0,
            "codice": c0.codice,
            "test": c0.test,
            "verificato": True,
            "percorso": "fast_path",
            "candidati": [c0],
            "telemetria": {
                "regime": regime["regime"],
                "k_parallelo": 1,
                "chiamate_llm": chiamate_llm,
                "token_generati": token_generati,
                "secondi": round(time.monotonic() - inizio, 2),
                "impronta_prefisso": motori.impronta_prefisso(prefisso),
            },
        }

    # Passo 1: Fan-Out Parallelo su prefisso KV condiviso (K candidati diversi).
    candidati = [c0]
    if k > 1:
        n_extra = k - 1
        temps = [TEMPERATURE_TORNEO[i % len(TEMPERATURE_TORNEO)] for i in range(n_extra)]
        semi = [2001 + i for i in range(n_extra)]
        ris_par = motori.chat_parallela(
            motore, modello, prefisso, n=n_extra, max_concorrenza=n_extra,
            temperature=temps, semi=semi, max_token=max_token, timeout=timeout,
            finestra=finestra, chiama=fn_chat,
        )
        for r in ris_par:
            chiamate_llm += 1
            token_generati += int((r.get("fine") or {}).get("token_generati") or 0)
            if r.get("errore") or not r.get("testo"):
                continue
            candidati.append(_costruisci_candidato(len(candidati), r["testo"]))

        validi = [c for c in candidati if _candidato_sano(c)]
        if validi:
            C.valuta_incrociata(validi, esegui=fn_esegui, file_extra=file_extra, moduli_extra=moduli_extra)

    migliore = C.scegli(candidati)
    percorso = "torneo_parallelo" if len(candidati) > 1 else "fast_path"
    tutti_verdi = bool(migliore and _tutti_test_verdi(migliore, ha_doctest=ha_doctest))

    # Passo 2: 1-Round Recursive Self-Aggregation (RSA) solo se il torneo non ha già un vincitore pulito.
    if usa_rsa and not tutti_verdi:
        genitori = seleziona_genitori_complementari(candidati, max_genitori=3)
        if genitori:
            msg_rsa = [
                {"role": "system", "content": PROMPT_RSA_SINTESI.format(n=len(genitori))},
                {"role": "user", "content": f"RICHIESTA:\n{richiesta}\n\n{_formatta_genitori_rsa(genitori)}"},
            ]
            try:
                testo_rsa, fine_rsa = fn_chat(motore, modello, msg_rsa, temperatura=0.1,
                                              max_token=max_token, timeout=timeout,
                                              **({"finestra": finestra} if finestra is not None else {}))
                chiamate_llm += 1
                token_generati += int((fine_rsa or {}).get("token_generati") or 0)
                c_rsa = _costruisci_candidato(len(candidati), testo_rsa)
                if _candidato_sano(c_rsa):
                    # Rivaluta il figlio RSA contro l'intero pool di test dei candidati + doctest.
                    pool = [c for c in candidati if _candidato_sano(c)] + [c_rsa]
                    C.valuta_incrociata(pool, esegui=fn_esegui, file_extra=file_extra, moduli_extra=moduli_extra)
                    candidati.append(c_rsa)
                    # Gate di non-regressione: RSA sostituisce il vincitore solo se ha merito >= migliore.
                    if migliore is None or C.merito(c_rsa) >= C.merito(migliore):
                        migliore = c_rsa
                        percorso = "rsa"
            except Exception:  # noqa: BLE001 — fail-safe: resta il miglior candidato del torneo
                pass

    verificato = bool(migliore and _tutti_test_verdi(migliore, ha_doctest=ha_doctest))
    return {
        "candidato": migliore,
        "codice": migliore.codice if migliore else None,
        "test": migliore.test if migliore else None,
        "verificato": verificato,
        "percorso": percorso,
        "candidati": candidati,
        "telemetria": {
            "regime": regime["regime"],
            "k_parallelo": k,
            "candidati_generati": len(candidati),
            "chiamate_llm": chiamate_llm,
            "token_generati": token_generati,
            "secondi": round(time.monotonic() - inizio, 2),
            "impronta_prefisso": motori.impronta_prefisso(prefisso),
        },
    }


# ---------- Fail-Before-Fix & Torneo Patch Multi-File (Suite B) ----------

def _estrai_test_riproduttore(testo: str) -> str | None:
    blocchi, _ = C.blocchi_recintati(testo or "")
    for _, corpo in blocchi:
        cod = corpo.strip()
        if cod and ("unittest" in cod or "def test_" in cod):
            try:
                ast.parse(cod)
                return cod
            except (SyntaxError, ValueError):
                continue
    return None


def _esegui_file_test_repo(sorgenti: dict[str, str], test_path: str, test_code: str,
                           esegui: Callable, *, timeout: int = 30) -> dict:
    """Esegue un singolo file di test unittest sopra una copia in memoria di `sorgenti`."""
    file_prova = dict(sorgenti)
    file_prova[test_path] = test_code
    radici = R.radici_import(file_prova)
    runner = R._codice_runner_test(radici, [test_path])
    file_prova["_runner_riproduttore_verice.py"] = runner
    return esegui(file_prova, ["_runner_riproduttore_verice"], timeout=timeout)


def _estrai_esiti_test(esito: dict | None) -> list[tuple[str, str, str]]:
    """Normalizza `esito['test']` in `[(tid, stato, dettaglio)]` per dict (`{'esito','dettaglio'}`) o tuple."""
    out = []
    for tid, val in ((esito or {}).get("test") or {}).items():
        if isinstance(val, dict):
            out.append((tid, str(val.get("esito") or ""), str(val.get("dettaglio") or "")))
        elif isinstance(val, (tuple, list)) and len(val) >= 1:
            out.append((tid, str(val[0]), str(val[1]) if len(val) > 1 else ""))
        else:
            out.append((tid, str(val), ""))
    return out


def verifica_fail_before_fix(
    sorgenti: dict[str, str],
    test_code: str | None,
    *,
    esegui: Callable | None = None,
    nome_file: str = "test_riproduttore_verice.py",
    timeout: int = 30,
) -> dict:
    """Gate deterministico Fail-Before-Fix: esegue il test riproduttore sul codice ORIGINALE.

    Il riproduttore è `valido=True` SOLO se:
    1. È Python sintatticamente valido (AST ok) e contiene almeno un test eseguito;
    2. Fallisce sul codice originale (almeno un test non passato);
    3. NON fallisce per errori di infrastruttura (SyntaxError/IndentationError/ImportError/ModuleNotFoundError).
    """
    if not test_code or not test_code.strip():
        return {"valido": False, "motivo": "test riproduttore assente", "esito": None}
    try:
        ast.parse(test_code)
    except (SyntaxError, ValueError) as e:
        return {"valido": False, "motivo": f"sintassi non valida: {e}", "esito": None}

    fn_esegui = esegui or C._esegui_locale
    esito = _esegui_file_test_repo(sorgenti, nome_file, test_code, fn_esegui, timeout=timeout)
    voci = _estrai_esiti_test(esito)
    if not voci:
        return {"valido": False, "motivo": "nessun test eseguito sul codice originale", "esito": esito}

    falliti = [(tid, det) for tid, st, det in voci if st != "passato"]
    if not falliti:
        return {"valido": False, "motivo": "il riproduttore passa già sul codice originale (non riproduce il bug)", "esito": esito}

    dettaglio_tot = "\n".join(det for _, det in falliti) + "\n" + str((esito or {}).get("dettaglio") or "")
    if _ERRORE_INFRA.search(dettaglio_tot):
        return {"valido": False, "motivo": "errore di import/sintassi nel riproduttore", "esito": esito}

    return {"valido": True, "motivo": f"riproduce il bug ({len(falliti)} test falliti sul codice originale)",
            "esito": esito, "nome_file": nome_file, "codice": test_code}


def _esegui_suite_repo(sorgenti: dict[str, str], test_esistenti: list[str],
                       riproduttore: dict | None, esegui: Callable, *, timeout: int = 45) -> dict:
    """Esegue test esistenti + (eventuale) riproduttore Fail-Before-Fix sui file patchati."""
    file_prova = dict(sorgenti)
    percorsi = list(test_esistenti)
    nome_rip = None
    if riproduttore and riproduttore.get("valido") and riproduttore.get("codice"):
        nome_rip = riproduttore.get("nome_file") or "test_riproduttore_verice.py"
        file_prova[nome_rip] = riproduttore["codice"]
        if nome_rip not in percorsi:
            percorsi.append(nome_rip)
    if not percorsi:
        return {"ok": True, "passati": 0, "totale": 0, "riproduttore_ok": True, "falliti": [], "dettaglio": ""}

    radici = R.radici_import(file_prova)
    file_prova["_runner_r3_verice.py"] = R._codice_runner_test(radici, percorsi)
    esito = esegui(file_prova, ["_runner_r3_verice"], timeout=timeout)
    voci = _estrai_esiti_test(esito)
    passati = sum(1 for _, st, _ in voci if st == "passato")
    falliti = [tid for tid, st, _ in voci if st != "passato"]
    riproduttore_ok = True
    if nome_rip:
        chiave_rip = nome_rip.replace(".py", "")
        voci_rip = [st for tid, st, _ in voci if chiave_rip in tid]
        riproduttore_ok = bool(voci_rip) and all(st == "passato" for st in voci_rip)
    dettagli = "\n".join(f"{tid}: {det[:400]}" for tid, st, det in voci if st != "passato")
    ok = bool(voci) and not falliti and riproduttore_ok
    return {"ok": ok, "passati": passati, "totale": len(voci),
            "riproduttore_ok": riproduttore_ok, "falliti": falliti, "dettaglio": dettagli[:2000]}


_RE_FILE_HEADING = re.compile(r"(?:^|\n)[ \t]*(?:#{1,4}|FILE:|\*\*)\s*`?([\w./-]+\.py)`?[^\n]*\n+[ \t]*```(?:python|py)?[^\n]*\n(.*?)^[ \t]*```", re.M | re.S | re.I)


def _estrai_modifiche_r3(testo: str, sorgenti: dict[str, str]) -> list[R.Modifica]:
    """Estrae modifiche con `repo.estrai_modifiche` (CERCA/SOSTITUISCI, FILE_COMPLETO, diff) e,
    in ripiego deterministico per modelli 4B che emettono blocchi ```python file=... o intestazioni
    seguite da ```python, mappa solo i file realmente esistenti in `sorgenti`."""
    mods, _ = R.estrai_modifiche(testo or "")
    if mods:
        return mods
    esistenti = sorted(sorgenti)
    out: list[R.Modifica] = []
    visti: set[str] = set()

    # Ripiego 1: blocchi ```python file=<percorso> o prima riga `# file=<percorso>`
    blocchi, _ = C.blocchi_recintati(testo or "")
    for intest, corpo in blocchi:
        if intest and not re.match(r"^(python|py)\b", intest, re.I) and "file" not in intest.lower():
            continue
        m_int = re.search(r"file\s*[=:]\s*[\"'`]?([\w./-]+\.py)", intest or "", re.I)
        nome_grezzo = m_int.group(1) if m_int else ""
        righe = corpo.splitlines()
        if not nome_grezzo and righe:
            m_prima = re.match(r"^\s*#\s*(?:file\s*[=:]\s*)?([\w./-]+\.py)\s*$", righe[0], re.I)
            if m_prima:
                nome_grezzo = m_prima.group(1)
                corpo = "\n".join(righe[1:])
        if not nome_grezzo:
            continue
        reale = R._risolvi_file(nome_grezzo, esistenti)
        if reale and reale not in visti and corpo.strip():
            visti.add(reale)
            out.append(R.Modifica(reale, "", corpo.rstrip() + "\n", completa=True))
    if out:
        return out

    # Ripiego 2: intestazione markdown `### app/file.py` seguita da blocco ```python
    for m in _RE_FILE_HEADING.finditer(testo or ""):
        reale = R._risolvi_file(m.group(1), esistenti)
        corpo = m.group(2)
        if reale and reale not in visti and corpo.strip():
            visti.add(reale)
            out.append(R.Modifica(reale, "", corpo.rstrip() + "\n", completa=True))
    return out


def torneo_repo_patch(
    motore,
    modello: str,
    richiesta: str,
    sorgenti: dict[str, str],
    *,
    test_esistenti: list[str] | None = None,
    hw: dict | None = None,
    k_parallelo: int | None = None,
    usa_fail_before_fix: bool = True,
    usa_rsa: bool = True,
    esegui: Callable | None = None,
    chiama: Callable | None = None,
    max_token: int = 2048,
    finestra: int | None = None,
    timeout: float = 180,
    seed_base: int = 3000,
) -> dict:
    """Torneo R3 per patch multi-file (Suite B):
    1. Sintetizza e valida un test riproduttore Fail-Before-Fix (deve fallire sul repo originale);
    2. Genera K patch in parallelo sullo stesso prefisso repo condiviso;
    3. Verifica ogni patch su `gate_statico` (AST + delta_sicurezza) + riproduttore + `test_esistenti`;
    4. Se nessuna passa tutto, esegue 1 round RSA fondendo le migliori patch parziali."""
    inizio = time.monotonic()
    fn_chat = chiama or motori.chat_completa
    fn_esegui = esegui or C._esegui_locale
    lib = R.libreria()
    regime = hardware.regime_esecuzione(hw or {"ram_gib": 16.0, "gpu": []})
    k = k_parallelo if k_parallelo is not None else max(1, min(6, regime["parallelo_consigliato"]))
    test_paths = list(test_esistenti) if test_esistenti is not None else [
        p for p in sorted(sorgenti) if p.endswith(".py") and (p.split("/")[-1].startswith("test_") or "/tests/" in f"/{p}")
    ]

    contesto_repo = "\n\n".join(
        f"### FILE: {p}\n```python\n{sorgenti[p]}\n```" for p in sorted(sorgenti)
    )
    chiamate_llm = 0

    # Passo 1: Riproduttore Fail-Before-Fix sul codice originale.
    riproduttore = {"valido": False, "motivo": "disattivato"}
    if usa_fail_before_fix:
        msg_rip = motori.ordina_prefisso_canonico(PROMPT_RIPRODUTTORE, contesto_repo, f"RICHIESTA:\n{richiesta}")
        try:
            testo_rip, _ = fn_chat(motore, modello, msg_rip, temperatura=0.0, max_token=1024, timeout=timeout,
                                   seed=seed_base,
                                   **({"finestra": finestra} if finestra is not None else {}))
            chiamate_llm += 1
            cod_rip = _estrai_test_riproduttore(testo_rip)
            riproduttore = verifica_fail_before_fix(sorgenti, cod_rip, esegui=fn_esegui)
        except Exception as e:  # noqa: BLE001 — fail-safe: prosegue con i soli test esistenti
            riproduttore = {"valido": False, "motivo": f"errore generazione riproduttore: {type(e).__name__}"}

    # Passo 2: Fan-Out parallelo delle patch candidate sul prefisso condiviso.
    file_modificabili = [p for p in sorted(sorgenti) if p not in set(test_paths)]
    elenco_file = ", ".join(file_modificabili) or ", ".join(sorted(sorgenti))
    sistema_patch = (
        f"Correggi il bug nel repository Python (file sorgenti: {elenco_file}). "
        "Puoi rispondere usando blocchi:\n"
        "<<<<<<< CERCA file=<percorso_esatto>\n...\n=======\n...\n>>>>>>> SOSTITUISCI\n"
        "oppure riscrivendo il file modificato con:\n"
        "<<<<<<< FILE_COMPLETO file=<percorso_esatto>\n...\n>>>>>>> FINE_FILE\n"
        "Usa SOLO percorsi reali elencati sopra, mai segnaposto."
    )
    extra_rip = (
        f"\n\nIl fix deve far passare anche questo test riproduttore del bug:\n```python\n{riproduttore['codice']}\n```"
        if riproduttore.get("valido") else ""
    )
    prefisso_patch = motori.ordina_prefisso_canonico(sistema_patch, contesto_repo, f"RICHIESTA:\n{richiesta}{extra_rip}")
    temps = [0.0] + [TEMPERATURE_TORNEO[i % len(TEMPERATURE_TORNEO)] for i in range(max(0, k - 1))]
    semi = [seed_base + i for i in range(k)]
    ris_par = motori.chat_parallela(
        motore, modello, prefisso_patch, n=k, max_concorrenza=k,
        temperature=temps, semi=semi, max_token=max_token, timeout=timeout,
        finestra=finestra, chiama=fn_chat,
    )
    chiamate_llm += len(ris_par)

    def _valuta_risposta_patch(indice: int, testo: str) -> dict:
        mods = _estrai_modifiche_r3(testo or "", sorgenti)
        if not mods:
            return {"indice": indice, "applicata": False, "ok": False, "punteggio": (0, 0, 0, 0),
                    "errore": "nessuna modifica estratta", "nuovi": None, "patch": ""}
        try:
            nuovi = R.applica_modifiche(mods, sorgenti)
        except Exception as e:  # noqa: BLE001
            return {"indice": indice, "applicata": False, "ok": False, "punteggio": (0, 0, 0, 0),
                    "errore": f"patch non applicabile: {e}", "nuovi": None, "patch": ""}
        patch_txt, _, _ = R.proposta_patch(nuovi, sorgenti)
        if not patch_txt.strip():
            return {"indice": indice, "applicata": False, "ok": False, "punteggio": (0, 0, 0, 0),
                    "errore": "patch vuota (nessun cambiamento)", "nuovi": nuovi, "patch": ""}
        statico = TTCV.gate_statico(sorgenti, nuovi, lib)
        if not statico.get("ok"):
            return {"indice": indice, "applicata": True, "ok": False, "statico_ok": False,
                    "punteggio": (0, 0, 0, 0), "errore": statico.get("dettaglio") or "gate statico/sicurezza fallito",
                    "nuovi": nuovi, "patch": patch_txt}
        din = _esegui_suite_repo({**sorgenti, **nuovi}, test_paths,
                                 riproduttore if riproduttore.get("valido") else None, fn_esegui)
        punteggio = (1 if din["ok"] else 0, 1 if din["riproduttore_ok"] else 0, din["passati"], -len(din["falliti"]))
        return {"indice": indice, "applicata": True, "ok": din["ok"], "statico_ok": True,
                "dinamico": din, "punteggio": punteggio, "errore": din["dettaglio"],
                "nuovi": nuovi, "patch": patch_txt}

    valutati = [_valuta_risposta_patch(r["indice"], r.get("testo") or "") for r in ris_par if not r.get("errore")]
    migliore = max(valutati, key=lambda x: x["punteggio"], default=None)
    percorso = "torneo_parallelo"

    # Passo 3: 1-Round RSA se nessuna patch supera tutti i test (incluso Fail-Before-Fix).
    if usa_rsa and (migliore is None or not migliore["ok"]):
        applicati = sorted([v for v in valutati if v.get("applicata")], key=lambda x: x["punteggio"], reverse=True)[:2]
        if applicati:
            riepilogo = "\n\n".join(
                f"### Patch candidata {i + 1}\n```diff\n{v['patch'][:2000]}\n```\nErrori:\n{(v.get('errore') or '')[:900]}"
                for i, v in enumerate(applicati)
            )
            msg_rsa = motori.ordina_prefisso_canonico(
                PROMPT_RSA_PATCH, contesto_repo,
                f"RICHIESTA:\n{richiesta}{extra_rip}\n\n{riepilogo}"
            )
            try:
                testo_rsa, _ = fn_chat(motore, modello, msg_rsa, temperatura=0.1, max_token=max_token, timeout=timeout,
                                       seed=seed_base + 50,
                                       **({"finestra": finestra} if finestra is not None else {}))
                chiamate_llm += 1
                v_rsa = _valuta_risposta_patch(len(valutati), testo_rsa)
                valutati.append(v_rsa)
                if migliore is None or v_rsa["punteggio"] >= migliore["punteggio"]:
                    migliore = v_rsa
                    percorso = "rsa"
            except Exception:  # noqa: BLE001
                pass

    return {
        "ok": bool(migliore and migliore.get("ok")),
        "applicata": bool(migliore and migliore.get("applicata")),
        "patch": migliore["patch"] if migliore else "",
        "nuovi": migliore["nuovi"] if migliore else None,
        "riproduttore": riproduttore,
        "percorso": percorso,
        "candidati_valutati": len(valutati),
        "telemetria": {
            "regime": regime["regime"],
            "k_parallelo": k,
            "chiamate_llm": chiamate_llm,
            "secondi": round(time.monotonic() - inizio, 2),
        },
    }
