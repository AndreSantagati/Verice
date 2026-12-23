"""
Benchmark Suite B congelato a 3 bracci × 20 nuovi repository × 3 esecuzioni per modello:
  1. `r3`: Verice R3 completo (`torneo_repo_patch`, Fail-Before-Fix + Torneo Parallelo k=4 + RSA);
  2. `r3_senza_fbf`: Verice R3 senza Fail-Before-Fix (`usa_fail_before_fix=False`, stesso k=4 + RSA);
  3. `bare_stesso_budget`: modello nudo con LO STESSO lettore patch (`_estrai_modifiche_r3` +
     `repo.applica_modifiche` + `gate_statico`) e LO STESSO budget di tempo d'orologio misurato su `r3`
     per quel `(repo, run)` (registra anche `bare_pass1`, il primo tentativo greedy T=0.0).

Salva ogni cella completata in JSONL per ripresa sicura e calcola riepilogo + test dei segni
appaiato (esatto a due code) fra i bracci.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

RADICE = Path(__file__).resolve().parents[1]
if str(RADICE / "src") not in sys.path:
    sys.path.insert(0, str(RADICE / "src"))

from verice import hardware as H
from verice import motori
from verice.vestiti.codice import codice as C
from verice.vestiti.codice import r3_torneo as R3C
from verice.vestiti.codice import repo as R
from verice.vestiti.codice import ttcv as TTCV

CASI_NUOVI_PATH = RADICE / "docs" / "misure" / "r3_prototipo" / "casi_suite_b_nuovi.json"
R3_TORNEO_PATH = RADICE / "src" / "verice" / "vestiti" / "codice" / "r3_torneo.py"
TEMPS_BARE = (0.0, 0.3, 0.5, 0.65, 0.75, 0.85, 0.9, 0.4, 0.6, 0.8)


def _sha256(percorso: Path) -> str:
    return hashlib.sha256(percorso.read_bytes()).hexdigest()


def _test_esistenti(sorgenti: dict[str, str]) -> list[str]:
    return [p for p in sorted(sorgenti)
            if p.endswith(".py") and (p.split("/")[-1].startswith("test_") or "/tests/" in f"/{p}")]


def _valuta_nascosti_repo(sorgenti_patchati: dict[str, str] | None, test_nascosti: dict[str, str]) -> bool:
    if not sorgenti_patchati:
        return False
    file_prova = {**sorgenti_patchati, **test_nascosti}
    radici = R.radici_import(file_prova)
    file_prova["_runner_nascosti_3arm.py"] = R._codice_runner_test(radici, sorted(test_nascosti))
    esito = C._esegui_locale(file_prova, ["_runner_nascosti_3arm"], timeout=30)
    voci = R3C._estrai_esiti_test(esito)
    return bool(voci) and all(st == "passato" for _, st, _ in voci)


def _esegui_bare_stesso_budget(
    motore,
    modello: str,
    caso: dict,
    *,
    budget_s: float,
    seed_base: int,
    k_lotto: int = 4,
    max_token: int = 2048,
    timeout: float = 180,
) -> dict:
    """Modello nudo con lo STESSO formato prompt/lettore patch (`_estrai_modifiche_r3` +
    `repo.applica_modifiche` + `gate_statico`) e lo STESSO budget di tempo `budget_s` di R3.

    Esegue prima il tentativo greedy T=0.0 (`bare_pass1`), poi continua a generare candidati nudi
    entro `budget_s` e seleziona senza sbirciare i test nascosti: fra le patch che superano
    `gate_statico` + `existing_tests`, vota la patch più frequente (self-consistency, parità al primo)."""
    sorgenti = caso["file"]
    test_paths = _test_esistenti(sorgenti)
    lib = R.libreria()
    contesto_repo = "\n\n".join(f"### FILE: {p}\n```python\n{sorgenti[p]}\n```" for p in sorted(sorgenti))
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
    prefisso = motori.ordina_prefisso_canonico(sistema_patch, contesto_repo, f"RICHIESTA:\n{caso['richiesta']}")

    def _valuta_testo(testo: str) -> dict:
        mods = R3C._estrai_modifiche_r3(testo or "", sorgenti)
        if not mods:
            return {"applicata": False, "ok_esistenti": False, "nuovi": None, "patch": ""}
        try:
            nuovi = R.applica_modifiche(mods, sorgenti)
        except Exception:  # noqa: BLE001
            return {"applicata": False, "ok_esistenti": False, "nuovi": None, "patch": ""}
        patch_txt, _, _ = R.proposta_patch(nuovi, sorgenti)
        if not patch_txt.strip():
            return {"applicata": False, "ok_esistenti": False, "nuovi": None, "patch": ""}
        statico = TTCV.gate_statico(sorgenti, nuovi, lib)
        if not statico.get("ok"):
            return {"applicata": True, "ok_esistenti": False, "nuovi": nuovi, "patch": patch_txt}
        din = R3C._esegui_suite_repo({**sorgenti, **nuovi}, test_paths, None, C._esegui_locale, timeout=20)
        return {"applicata": True, "ok_esistenti": bool(din["ok"]), "nuovi": nuovi, "patch": patch_txt}

    t0 = time.monotonic()
    tentativi: list[dict] = []

    # Tentativo 0 (greedy T=0.0): funge anche da misura `bare_pass1`.
    try:
        testo0, _ = motori.chat_completa(motore, modello, prefisso, temperatura=0.0, max_token=max_token,
                                         timeout=timeout, seed=seed_base)
    except Exception:  # noqa: BLE001
        testo0 = ""
    v0 = _valuta_testo(testo0)
    v0["indice"] = 0
    tentativi.append(v0)

    # Continua a generare candidati nudi in parallelo finché resta tempo nel budget `budget_s`.
    idx = 1
    while (time.monotonic() - t0) < budget_s and idx < 16:
        restante = max(5.0, budget_s - (time.monotonic() - t0))
        n_batch = min(k_lotto, 16 - idx)
        temps = [TEMPS_BARE[(idx + j) % len(TEMPS_BARE)] for j in range(n_batch)]
        semi = [seed_base + idx + j for j in range(n_batch)]
        ris_par = motori.chat_parallela(
            motore, modello, prefisso, n=n_batch, max_concorrenza=n_batch,
            temperature=temps, semi=semi, max_token=max_token, timeout=min(timeout, max(30.0, restante * 2.0)),
        )
        for r in ris_par:
            if r.get("errore"):
                continue
            v = _valuta_testo(r.get("testo") or "")
            v["indice"] = idx
            tentativi.append(v)
            idx += 1

    secondi = round(time.monotonic() - t0, 2)
    pass1_ok = _valuta_nascosti_repo({**sorgenti, **v0["nuovi"]} if v0.get("nuovi") else None, caso["test_nascosti"])

    # Selezione senza oracolo nascosto: patch valide sui test esistenti, votate per frequenza (parità al primo).
    validi = [v for v in tentativi if v["ok_esistenti"] and v.get("nuovi")]
    if validi:
        conteggi = Counter(v["patch"] for v in validi)
        scelto = max(validi, key=lambda v: (conteggi[v["patch"]], -v["indice"]))
    else:
        applicati = [v for v in tentativi if v["applicata"] and v.get("nuovi")]
        scelto = applicati[0] if applicati else None

    scelto_ok = _valuta_nascosti_repo({**sorgenti, **scelto["nuovi"]} if scelto else None, caso["test_nascosti"])
    return {
        "passato": scelto_ok,
        "applicata": bool(scelto and scelto["applicata"]),
        "pass1_ok": pass1_ok,
        "pass1_applicata": bool(v0["applicata"]),
        "tentativi": len(tentativi),
        "secondi": secondi,
        "budget_s": round(budget_s, 2),
    }


def _p_valore_segni(solo_a: int, solo_b: int) -> float:
    """Test esatto dei segni (McNemar esatto binomiale a due code) su coppie discordanti."""
    n = solo_a + solo_b
    if n == 0:
        return 1.0
    k = min(solo_a, solo_b)
    coda = sum(math.comb(n, i) for i in range(k + 1)) / (2 ** n)
    return round(min(1.0, 2.0 * coda), 5)


def riepiloga_jsonl(percorso_jsonl: Path, modelli: list[str]) -> dict:
    righe = [json.loads(r) for r in percorso_jsonl.read_text(encoding="utf-8").splitlines() if r.strip()]
    out: dict = {"data_utc": datetime.now(timezone.utc).isoformat(),
                 "sha256_r3_torneo": _sha256(R3_TORNEO_PATH),
                 "sha256_casi": _sha256(CASI_NUOVI_PATH),
                 "totale_record": len(righe), "modelli": {}}
    for mod in modelli:
        rm = [r for r in righe if r["modello"] == mod]
        if not rm:
            continue
        bracci = {}
        for nome in ("r3", "r3_senza_fbf", "bare_stesso_budget", "bare_pass1"):
            if nome == "bare_pass1":
                passati = [bool(r["bare_stesso_budget"]["pass1_ok"]) for r in rm]
                app = [bool(r["bare_stesso_budget"]["pass1_applicata"]) for r in rm]
                tempi = []
            else:
                passati = [bool(r[nome]["passato"]) for r in rm]
                app = [bool(r[nome]["applicata"]) for r in rm]
                tempi = [float(r[nome]["secondi"]) for r in rm]
            per_run = {}
            for run_i in sorted({r["run"] for r in rm}):
                rr = [r for r in rm if r["run"] == run_i]
                p_run = sum(1 for r in rr if (r["bare_stesso_budget"]["pass1_ok"] if nome == "bare_pass1" else r[nome]["passato"]))
                per_run[f"run_{run_i}"] = f"{p_run}/{len(rr)}"
            bracci[nome] = {
                "passati": sum(passati), "totale": len(passati),
                "pass_rate_pct": round(100.0 * sum(passati) / max(1, len(passati)), 1),
                "applicate": sum(app),
                "tempo_tot_s": round(sum(tempi), 1) if tempi else None,
                "tempo_medio_s": round(sum(tempi) / len(tempi), 2) if tempi else None,
                "per_run": per_run,
            }
        # Confronti appaiati (McNemar esatto)
        def _confronto(a_fn, b_fn):
            solo_a = sum(1 for r in rm if a_fn(r) and not b_fn(r))
            solo_b = sum(1 for r in rm if b_fn(r) and not a_fn(r))
            return {"solo_a": solo_a, "solo_b": solo_b, "p_due_code": _p_valore_segni(solo_a, solo_b)}

        spill_r3 = sum(1 for r in rm if r["r3"].get("spill_wddm"))
        fbf_validi = sum(1 for r in rm if r["r3"].get("riproduttore_valido"))
        out["modelli"][mod] = {
            "n_celle": len(rm),
            "bracci": bracci,
            "fbf_validi": f"{fbf_validi}/{len(rm)}",
            "spill_wddm_r3": spill_r3,
            "confronti_appaiati": {
                "r3_vs_r3_senza_fbf": _confronto(lambda r: r["r3"]["passato"], lambda r: r["r3_senza_fbf"]["passato"]),
                "r3_vs_bare_stesso_budget": _confronto(lambda r: r["r3"]["passato"], lambda r: r["bare_stesso_budget"]["passato"]),
                "r3_vs_bare_pass1": _confronto(lambda r: r["r3"]["passato"], lambda r: r["bare_stesso_budget"]["pass1_ok"]),
            },
        }
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Benchmark Suite B 3 bracci × 20 nuovi repo × 3 run")
    p.add_argument("--modelli", nargs="+", default=["qwen3.5:4b", "gemma4:e4b"])
    p.add_argument("--runs", type=int, default=3)
    p.add_argument("--k", type=int, default=4)
    p.add_argument("--url", default=None)
    p.add_argument("--jsonl", default=str(RADICE / "docs" / "misure" / "r3_prototipo" / "suite_b_nuovi_3arm_esecuzioni.jsonl"))
    p.add_argument("--summary", default=str(RADICE / "docs" / "misure" / "r3_prototipo" / "suite_b_nuovi_3arm_riepilogo.json"))
    args = p.parse_args(argv)

    casi = json.loads(CASI_NUOVI_PATH.read_text(encoding="utf-8"))["suite_b_nuovi"]
    jsonl_path = Path(args.jsonl)
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    fatti: set[tuple[str, int, str]] = set()
    if jsonl_path.exists():
        for riga in jsonl_path.read_text(encoding="utf-8").splitlines():
            if riga.strip():
                d = json.loads(riga)
                fatti.add((d["modello"], int(d["run"]), d["caso_id"]))

    hw = H.rileva()
    g = H.gpu_dedicata(hw)
    vram_tot = (g or {}).get("vram_gib")

    for mod in args.modelli:
        if args.url:
            tipo = "ollama" if ":11434" in args.url else "openai"
            motore = motori.Motore(tipo, "Ollama" if tipo == "ollama" else "llama.cpp", args.url, [mod])
        else:
            trovati = motori.scopri()
            motore = next((m for m in trovati if mod in m.modelli), trovati[0] if trovati else None)
            if motore is None:
                raise RuntimeError("Nessun motore locale raggiungibile.")

        # Precarica a caldo il modello prima delle misure (evita spill/cold-load su caso 1).
        try:
            motori.chat_completa(motore, mod, [{"role": "user", "content": "ok"}], temperatura=0.0, max_token=8, timeout=60)
        except Exception:  # noqa: BLE001
            pass

        for run_i in range(1, args.runs + 1):
            for idx_c, caso in enumerate(casi):
                chiave = (mod, run_i, caso["id"])
                if chiave in fatti:
                    continue
                seed_r3 = run_i * 10000 + idx_c * 100
                seed_nofbf = seed_r3 + 5000
                seed_bare = seed_r3 + 8000

                # Braccio 1: R3 completo
                w0 = H.memoria_gpu_condivisa_windows()
                t0 = time.monotonic()
                es_r3 = R3C.torneo_repo_patch(
                    motore, mod, caso["richiesta"], caso["file"], hw=hw, k_parallelo=args.k,
                    usa_fail_before_fix=True, usa_rsa=True, seed_base=seed_r3,
                )
                dt_r3 = round(time.monotonic() - t0, 2)
                w1 = H.memoria_gpu_condivisa_windows()
                spill_r3 = H.controlla_spill_wddm(w0, w1, vram_totale_gib=vram_tot)
                fusi_r3 = {**caso["file"], **es_r3["nuovi"]} if es_r3.get("nuovi") else None
                ok_r3 = _valuta_nascosti_repo(fusi_r3, caso["test_nascosti"])

                # Braccio 2: R3 senza Fail-Before-Fix
                t1 = time.monotonic()
                es_nofbf = R3C.torneo_repo_patch(
                    motore, mod, caso["richiesta"], caso["file"], hw=hw, k_parallelo=args.k,
                    usa_fail_before_fix=False, usa_rsa=True, seed_base=seed_nofbf,
                )
                dt_nofbf = round(time.monotonic() - t1, 2)
                fusi_nofbf = {**caso["file"], **es_nofbf["nuovi"]} if es_nofbf.get("nuovi") else None
                ok_nofbf = _valuta_nascosti_repo(fusi_nofbf, caso["test_nascosti"])

                # Braccio 3: Bare con stesso lettore patch e stesso budget di tempo di R3
                es_bare = _esegui_bare_stesso_budget(
                    motore, mod, caso, budget_s=max(1.0, dt_r3), seed_base=seed_bare, k_lotto=args.k,
                )

                rec = {
                    "modello": mod, "run": run_i, "caso_id": caso["id"],
                    "r3": {
                        "passato": ok_r3, "applicata": bool(es_r3["applicata"]),
                        "riproduttore_valido": bool(es_r3["riproduttore"].get("valido")),
                        "percorso": es_r3["percorso"], "secondi": dt_r3,
                        "spill_wddm": bool(spill_r3["spill"]),
                    },
                    "r3_senza_fbf": {
                        "passato": ok_nofbf, "applicata": bool(es_nofbf["applicata"]),
                        "percorso": es_nofbf["percorso"], "secondi": dt_nofbf,
                    },
                    "bare_stesso_budget": es_bare,
                }
                with jsonl_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fatti.add(chiave)
                print(f"[{mod} r{run_i} {idx_c+1:02d}/20 {caso['id']}] "
                      f"R3={int(ok_r3)}({dt_r3:.1f}s,fbf={int(rec['r3']['riproduttore_valido'])}) "
                      f"noFBF={int(ok_nofbf)}({dt_nofbf:.1f}s) "
                      f"bare={int(es_bare['passato'])}(p1={int(es_bare['pass1_ok'])},{es_bare['secondi']:.1f}s,n={es_bare['tentativi']})",
                      flush=True)

    summary = riepiloga_jsonl(jsonl_path, args.modelli)
    Path(args.summary).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("=== SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
