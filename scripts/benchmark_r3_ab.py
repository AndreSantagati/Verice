"""
Benchmark A/B per il prototipo Verice R3 (Torneo Parallelo + Fail-Before-Fix + RSA + DCCD + WDDM Guard).

Confronta i bracci direttamente contro i casi congelati di `docs/misure/codice_r2/casi_codice_r2.json`
(Suite A e Suite B) e contro un mini-banco deterministico GRC di vincoli comparativi/omoglifi/prosa,
registrando qualità, latenza, token e telemetria WDDM Shared GPU Memory (anti-spill silenzioso su Windows).

Uso (a GPU libera):
  python scripts/benchmark_r3_ab.py --track suite_b --modello gemma4:e4b --k 4
  python scripts/benchmark_r3_ab.py --track suite_a --modello qwen3.5:4b --k 6 --limite 8
  python scripts/benchmark_r3_ab.py --track grc_r3 --modello qwen3.5:4b
"""
from __future__ import annotations

import argparse
import json
import sys
import time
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
from verice.vestiti.grc import r3_neurosimbolico as R3G

CASI_R2_PATH = RADICE / "docs" / "misure" / "codice_r2" / "casi_codice_r2.json"

# Mini-banco GRC per misurare vincoli comparativi, omoglifi ID e falsi positivi (baseline vs R3).
CASI_GRC_R3 = [
    {"id": "g01_unita_equivalenti", "atteso": "supportata",
     "aff": {"id": "AF1", "testo": "CT-01 prevede la notifica degli incidenti entro 3 giorni."},
     "ev": [{"ev_id": "E1", "id_blocco": "B1", "file": "policy.md", "testo": "CT-01: notifica incidenti entro 72 ore."}]},
    {"id": "g02_soglia_allentata", "atteso": "contraddetta",
     "aff": {"id": "AF2", "testo": "CT-01 prevede la notifica degli incidenti entro 5 giorni."},
     "ev": [{"ev_id": "E1", "id_blocco": "B1", "file": "policy.md", "testo": "CT-01: notifica incidenti entro 72 ore."}]},
    {"id": "g03_minimo_indebolito", "atteso": "contraddetta",
     "aff": {"id": "AF3", "testo": "CT-02 richiede password di almeno 8 caratteri."},
     "ev": [{"ev_id": "E1", "id_blocco": "B2", "file": "policy.md", "testo": "CT-02: password di almeno 12 caratteri."}]},
    {"id": "g04_direzione_invertita", "atteso": "contraddetta",
     "aff": {"id": "AF4", "testo": "CT-03 impone risposta in almeno 24 ore."},
     "ev": [{"ev_id": "E1", "id_blocco": "B3", "file": "policy.md", "testo": "CT-03: risposta entro 24 ore."}]},
    {"id": "g05_omoglifo_id", "atteso": "contraddetta",
     "aff": {"id": "AF5", "testo": "La deroga BF-1HTJO è stata approvata dal CISO."},
     "ev": [{"ev_id": "E1", "id_blocco": "B4", "file": "deroghe.md", "testo": "Deroga approvata: codice BF-1HTJ0."}]},
    {"id": "g06_soggetto_terzo_prosa", "atteso": "contraddetta",
     "aff": {"id": "AF6", "testo": "Il fornitore esterno gestisce le chiavi crittografiche principali."},
     "ev": [{"ev_id": "E1", "id_blocco": "B5", "file": "policy.md",
             "testo": "Le chiavi crittografiche principali sono gestite esclusivamente dal team interno con doppia custodia."}]},
]


def _valuta_nascosti_singolo(codice: str | None, test_nascosti: str) -> bool:
    if not codice:
        return False
    esito = C._esegui_locale({"soluzione.py": codice, "test_nascosti.py": test_nascosti}, ["test_nascosti"], timeout=30)
    voci = R3C._estrai_esiti_test(esito)
    return bool(voci) and all(st == "passato" for _, st, _ in voci)


def _valuta_nascosti_repo(sorgenti_patchati: dict[str, str] | None, test_nascosti: dict[str, str]) -> bool:
    if not sorgenti_patchati:
        return False
    file_prova = {**sorgenti_patchati, **test_nascosti}
    percorsi = sorted(test_nascosti)
    radici = R.radici_import(file_prova)
    file_prova["_runner_nascosti_r3.py"] = R._codice_runner_test(radici, percorsi)
    esito = C._esegui_locale(file_prova, ["_runner_nascosti_r3"], timeout=45)
    voci = R3C._estrai_esiti_test(esito)
    return bool(voci) and all(st == "passato" for _, st, _ in voci)


def _trova_motore(url: str | None, modello: str) -> motori.Motore:
    if url:
        tipo = "ollama" if ":11434" in url else "openai"
        nome = "Ollama" if tipo == "ollama" else "llama.cpp"
        return motori.Motore(tipo, nome, url, [modello])
    trovati = motori.scopri()
    for m in trovati:
        if modello in m.modelli:
            return m
    if trovati:
        return trovati[0]
    raise RuntimeError("Nessun motore locale raggiungibile (avvia Ollama o llama-server).")


def esegui_suite_a(motore, modello: str, hw: dict, *, k: int, limite: int | None) -> dict:
    dati = json.loads(CASI_R2_PATH.read_text(encoding="utf-8"))
    casi = dati["suite_a"][:limite] if limite else dati["suite_a"]
    risultati = []
    for caso in casi:
        wddm_prima = H.memoria_gpu_condivisa_windows()
        t0 = time.monotonic()
        esito = R3C.torneo_sintesi(motore, modello, caso["richiesta"], hw=hw, k_parallelo=k, forza_torneo=True, usa_rsa=True)
        dt = round(time.monotonic() - t0, 2)
        wddm_dopo = H.memoria_gpu_condivisa_windows()
        g = H.gpu_dedicata(hw)
        spill = H.controlla_spill_wddm(wddm_prima, wddm_dopo, vram_totale_gib=(g or {}).get("vram_gib"))
        passato = _valuta_nascosti_singolo(esito.get("codice"), caso["test_nascosti"])
        risultati.append({
            "id": caso["id"], "passato": passato, "percorso": esito["percorso"],
            "secondi": dt, "telemetria": esito["telemetria"], "spill_wddm": spill["spill"],
        })
    passati = sum(1 for r in risultati if r["passato"])
    return {"track": "suite_a", "modello": modello, "k": k, "passati": passati, "totale": len(risultati),
            "pass_rate_pct": round(100.0 * passati / max(1, len(risultati)), 1), "casi": risultati}


def esegui_suite_b(motore, modello: str, hw: dict, *, k: int, limite: int | None) -> dict:
    dati = json.loads(CASI_R2_PATH.read_text(encoding="utf-8"))
    casi = dati["suite_b"][:limite] if limite else dati["suite_b"]
    risultati = []
    for caso in casi:
        wddm_prima = H.memoria_gpu_condivisa_windows()
        t0 = time.monotonic()
        esito = R3C.torneo_repo_patch(motore, modello, caso["richiesta"], caso["file"], hw=hw, k_parallelo=k,
                                      usa_fail_before_fix=True, usa_rsa=True)
        dt = round(time.monotonic() - t0, 2)
        wddm_dopo = H.memoria_gpu_condivisa_windows()
        g = H.gpu_dedicata(hw)
        spill = H.controlla_spill_wddm(wddm_prima, wddm_dopo, vram_totale_gib=(g or {}).get("vram_gib"))
        fusi = {**caso["file"], **esito["nuovi"]} if esito.get("nuovi") else None
        passato = _valuta_nascosti_repo(fusi, caso["test_nascosti"])
        risultati.append({
            "id": caso["id"], "passato": passato, "applicata": esito["applicata"],
            "riproduttore_valido": bool(esito["riproduttore"].get("valido")),
            "percorso": esito["percorso"], "secondi": dt, "spill_wddm": spill["spill"],
        })
    passati = sum(1 for r in risultati if r["passato"])
    return {"track": "suite_b", "modello": modello, "k": k, "passati": passati, "totale": len(risultati),
            "pass_rate_pct": round(100.0 * passati / max(1, len(risultati)), 1), "casi": risultati}


def esegui_grc_r3(motore, modello: str, hw: dict) -> dict:
    risultati = []
    for caso in CASI_GRC_R3:
        t0 = time.monotonic()
        v = R3G.verifica_affermazione_r3(caso["aff"], caso["ev"], motore=motore, modello=modello, hw=hw)
        dt = round(time.monotonic() - t0, 2)
        risultati.append({
            "id": caso["id"], "atteso": caso["atteso"], "esito": v.get("esito"),
            "corretto": v.get("esito") == caso["atteso"], "metodo": v.get("metodo"),
            "dccd": bool(v.get("dccd_attivo")), "secondi": dt,
        })
    corretti = sum(1 for r in risultati if r["corretto"])
    return {"track": "grc_r3", "modello": modello, "corretti": corretti, "totale": len(risultati),
            "accuratezza_pct": round(100.0 * corretti / max(1, len(risultati)), 1), "casi": risultati}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Benchmark A/B Verice R3 (a GPU libera)")
    p.add_argument("--track", choices=("suite_a", "suite_b", "grc_r3"), required=True)
    p.add_argument("--modello", required=True)
    p.add_argument("--url", default=None, help="URL motore locale (default: auto-scoperta)")
    p.add_argument("--k", type=int, default=4, help="Numero candidati paralleli per il torneo")
    p.add_argument("--limite", type=int, default=None, help="Numero massimo di casi da eseguire")
    p.add_argument("--out", default=None, help="Percorso file JSON di uscita")
    args = p.parse_args(argv)

    hw = H.rileva()
    motore = _trova_motore(args.url, args.modello)
    if args.track == "suite_a":
        res = esegui_suite_a(motore, args.modello, hw, k=args.k, limite=args.limite)
    elif args.track == "suite_b":
        res = esegui_suite_b(motore, args.modello, hw, k=args.k, limite=args.limite)
    else:
        res = esegui_grc_r3(motore, args.modello, hw)

    res["data_utc"] = datetime.now(timezone.utc).isoformat()
    res["regime"] = H.regime_esecuzione(hw)
    testo = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(testo, encoding="utf-8")
    print(testo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
