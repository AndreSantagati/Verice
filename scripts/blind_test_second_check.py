"""Blind test of the Defender rule and of the second check (`verice.epistemic.second_check`).

Three steps, each with its own command:

    tune    measures the threshold on OLD data and freezes it in `threshold.json`
    run     checks the new sentences three times, without ever reading their labels
    report  opens the labels, only after the three runs, and applies the rules frozen on 2026-12-29

`run` can be stopped with Ctrl+C at any time: the same command starts again from where it was.
Each sentence is checked against its own document, as in a Project that holds that document alone.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from verice import epistemic as EP  # noqa: E402
from verice import motori  # noqa: E402
from verice.epistemic import second_check as SC  # noqa: E402
from verice.progetti import budget_documenti_interi  # noqa: E402

RUNS = 3
LARGEST_WINDOW = 32768
LOCALE = "en"
THRESHOLDS = (0.0, -1.0, 1.0, -2.0, 2.0)      # in order of preference when the result is the same

# Frozen rules
MAX_TRUE_STOPPED = 7                          # percent
MIN_WRONG, MIN_TRUE = 10, 75
MIN_RULE_STOPS = 5
MIN_EXTRA_WRONG = 3

COLUMNS = {"id": "id", "document": "document", "documento": "document", "file": "document",
           "sentence": "sentence", "frase": "sentence", "text": "sentence"}
LABEL_COLUMNS = {"label": "label", "etichetta": "label", "error_type": "type", "type": "type", "tipo": "type",
                 "tipo_errore": "type"}
LABELS = {"true": "true", "correct": "true", "vera": "true", "vero": "true",
          "wrong": "wrong", "false": "wrong", "error": "wrong", "falsa": "wrong", "falso": "wrong", "sbagliata": "wrong",
          "absent": "absent", "assente": "absent", "not_found": "absent"}


# ---------- Files ----------

def read_rows(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".csv":
        first = text.split("\n", 1)[0]
        return list(csv.DictReader(text.splitlines(), delimiter=";" if first.count(";") > first.count(",") else ","))
    if path.suffix.lower() == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    data = json.loads(text)
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        if len(lists) != 1:
            raise SystemExit(f"{path.name}: expected a list of rows.")
        data = lists[0]
    return data


def read_sentences(path: Path) -> list[dict]:
    """ID, document and sentence. Any other column stops the test: it could be a label or a quote."""
    out = []
    for row in read_rows(path):
        extra = sorted(str(k) for k in row if str(k).strip().lower() not in COLUMNS)
        if extra:
            raise SystemExit(f"{path.name} also has the columns {', '.join(extra)}: only ID, document and sentence are "
                             "allowed, or the test is no longer blind. Nothing was read or run.")
        item = {COLUMNS[str(k).strip().lower()]: str(v).strip() for k, v in row.items()}
        if set(item) != {"id", "document", "sentence"} or not all(item.values()):
            raise SystemExit(f"{path.name}: a row does not have an ID, a document and a sentence.")
        out.append(item)
    if not out or len({s["id"] for s in out}) != len(out):
        raise SystemExit(f"{path.name}: no sentences, or the same ID twice.")
    return out


def read_labels(path: Path, ids: set[str]) -> dict[str, dict]:
    labels: dict[str, dict] = {}
    for row in read_rows(path):
        low = {str(k).strip().lower(): v for k, v in row.items()}
        found = {name: str(low[k] or "").strip() for k, name in LABEL_COLUMNS.items() if k in low}
        raw = found.get("label", "").lower().replace(" ", "_")
        if raw not in LABELS:
            raise SystemExit(f"{path.name}: label {raw!r} not understood (expected true, wrong or absent).")
        labels[str(low.get("id") or "").strip()] = {"label": LABELS[raw], "type": found.get("type") or "-"}
    if set(labels) != ids:
        raise SystemExit(f"{path.name}: the IDs are not the ones of the test ({len(set(labels) ^ ids)} differ).")
    return labels


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def code_id() -> str:
    files = sorted((ROOT / "src" / "verice").rglob("*.py"))
    return sha256("".join(f"{f.relative_to(ROOT).as_posix()} {sha256(f.read_bytes())}\n" for f in files).encode())[:16]


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------- Verice, called as its audit page does ----------

class Checker:
    def __init__(self, model: str):
        engine = next((m for m in motori.scopri() if m.tipo == "ollama" and model in m.modelli), None)
        if engine is None:
            raise SystemExit(f"Ollama is not running, or it does not have {model}. Start it with: ollama serve")
        self.engine, self.model, self.digest = engine, model, engine.digests.get(model, "")
        self.files, self.store = None, None
        if not self.digest:
            raise SystemExit(f"Ollama does not give the fingerprint of {model}: the threshold could not be tied to it.")

    def open(self, files: list[tuple[str, bytes]], sentences: list[str]) -> None:
        key = [(name, sha256(data)) for name, data in files]
        if key != self.files:                       # several drafts on the same folder: read it once
            if self.store is not None:
                self.store.close()
            self.files, self.store = key, EP.EpistemicStore(":memory:")
            for name, data in files:
                EP.compile_tier0(self.store, filename=name, data=data, finalize=False)
            EP.finalize_compilation(self.store)
        self.documents = EP.whole_documents_for(self.store, sentences, budget_documenti_interi(LARGEST_WINDOW))
        text = "".join(sp["verbatim_masked"] + " " * 12 for sp in self.documents)
        self.window = motori.finestra_a_gradini(motori.stima_token([{"content": text}]),
                                                motori.MARGINE_RISPOSTA_CHAT, 8192)

    def _call(self, messages: list[dict], **kw) -> tuple[str, dict]:
        return motori.chat_completa(self.engine, self.model, messages, temperatura=0.0, finestra=self.window,
                                    keep_alive="10m", **kw)

    def verify(self, sentence: str) -> dict:
        res = EP.verify_claim(self.store, sentence, locale=LOCALE, documents=self.documents,
                              llm_call=lambda msgs, schema: self._call(msgs, schema=schema, max_token=420)[0])
        return {k: res.get(k) for k in ("verdict", "stage", "evidence_span_id", "evidence_filename", "reasoning")}

    def margin(self, sentence: str, span_id: str) -> float | None:
        source = SC.source_text(self.store, span_id, max_chars=SC.chars_for_window(self.window))
        _, end = self._call(SC.messages(sentence, source), max_token=1, top_logprobs=SC.TOP_TOKENS)
        if end.get("primo_token") is None:
            raise SystemExit("Ollama does not return the token probabilities: update it. The second check stays off.")
        return SC.margin(end["primo_token"])


class Log:
    """One line per result, written at once: a stopped run loses at most one sentence."""

    def __init__(self, path: Path):
        self.path, self.done = path, {}
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            raw = path.read_bytes()
            whole = raw[:raw.rfind(b"\n") + 1]          # a line cut in half by the stop is measured again
            if whole != raw:
                path.write_bytes(whole)
            for line in whole.decode("utf-8").splitlines():
                row = json.loads(line)
                self.done.setdefault(row["id"], {}).update(row)

    def add(self, row: dict) -> None:
        with self.path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.done.setdefault(row["id"], {}).update(row)


def check_group(checker: Checker, log: Log, files: list[tuple[str, bytes]], items: list[dict], progress) -> None:
    """First all the verdicts, then all the second checks: the engine reads each document once per step."""
    def missing_margin(i: dict) -> bool:
        r = log.done.get(i["id"], {})
        return r.get("stage") in SC.MODEL_APPROVAL_STAGES and "margin" not in r

    if all(i["id"] in log.done and not missing_margin(i) for i in items):
        progress(len(items))
        return
    checker.open(files, [i["sentence"] for i in items])
    for i in items:
        if i["id"] not in log.done:
            log.add({"id": i["id"], **checker.verify(i["sentence"])})
        progress(1)
    for i in items:
        if missing_margin(i):
            log.add({"id": i["id"], "margin": checker.margin(i["sentence"], log.done[i["id"]]["evidence_span_id"])})


def progress_printer(title: str, total: int):
    start, state = time.monotonic(), {"n": 0}

    def step(n: int) -> None:
        state["n"] += n
        print(f"\r{title}: {state['n']}/{total}  {(time.monotonic() - start) / 60:.1f} min ", end="", flush=True)
        if state["n"] >= total:
            print()
    return step


# ---------- The three arms and the frozen rules ----------

def stops(row: dict, threshold: float) -> dict[str, bool]:
    rule = row["stage"] == "defender_falsified_alarm"
    gate = row["margin"] is None or row["margin"] > threshold
    return {"rule": rule, "gate": gate, "both": rule or gate}


def in_scope(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["stage"] in SC.MODEL_APPROVAL_STAGES]


def count(rows: list[dict], threshold: float) -> dict:
    """Wrong and true approvals of v0.3 given by the model, and how many of each every arm stops."""
    scope = in_scope(rows)
    out = {"v03": [sum(r["label"] != "true" for r in scope), sum(r["label"] == "true" for r in scope)]}
    for arm in ("rule", "gate", "both"):
        hit = [r for r in scope if stops(r, threshold)[arm]]
        out[arm] = [sum(r["label"] != "true" for r in hit), sum(r["label"] == "true" for r in hit)]
    return out


def judge_run(c: dict) -> dict[str, str]:
    """One run: the rule, and the second check judged both on top of the rule and alone."""
    (wrong, true), few = c["v03"], c["v03"][0] < MIN_WRONG or c["v03"][1] < MIN_TRUE

    def few_true(stopped: list[int]) -> bool:
        return stopped[1] * 100 <= MAX_TRUE_STOPPED * true

    def passes(stopped: list[int]) -> bool:
        return stopped[0] * 2 >= wrong and few_true(stopped)

    extra_wrong, extra_true = c["both"][0] - c["rule"][0], c["both"][1] - c["rule"][1]
    rule_ok = c["rule"][0] >= c["rule"][1] and few_true(c["rule"])
    check_ok = passes(c["both"]) and extra_wrong >= MIN_EXTRA_WRONG and extra_wrong >= extra_true
    return {
        "rule": "inconclusive" if few or sum(c["rule"]) < MIN_RULE_STOPS else "pass" if rule_ok else "fail",
        "check_with_rule": "inconclusive" if few else "pass" if check_ok else "fail",
        "check_alone": "inconclusive" if few else "pass" if passes(c["gate"]) else "fail",
    }


def decide(runs: list[dict[str, str]]) -> dict[str, str]:
    """At least two equal results out of three decide."""
    def majority(key: str) -> str:
        result, times = Counter(r[key] for r in runs).most_common(1)[0]
        return result if times >= 2 else "inconclusive"
    rule = majority("rule")
    return {"rule": rule, "second_check": majority("check_with_rule" if rule == "pass" else "check_alone")}


def fisher(stopped: list[int], total: list[int]) -> float:
    """One-sided: the chance of stopping at least this many wrong ones if the arm could not tell them from the true."""
    n, k = sum(total), sum(stopped)
    ways = sum(math.comb(total[0], w) * math.comb(total[1], k - w)
               for w in range(stopped[0], min(total[0], k) + 1) if k - w <= total[1])
    return ways / math.comb(n, k)


# ---------- Commands ----------

def tune(a: argparse.Namespace) -> None:
    out = a.output
    if (out / "threshold.json").exists():
        raise SystemExit(f"{out / 'threshold.json'} is already there: the threshold is frozen.")
    checker = Checker(a.model)
    config = {"model": a.model, "digest": checker.digest, "setup": SC.setup_id(), "code": code_id()}
    keep_same(out / "tuning_setup.json", config)
    log = Log(out / "tuning.jsonl")
    old, groups, labels = a.old_data, [], {}
    for draft in json.loads((old / "drafts.json").read_text(encoding="utf-8")):
        files = [(f.name, f.read_bytes()) for f in sorted((old / draft["folder"]).glob("*.pdf"))]
        items = []
        for n, (sentence, ok) in enumerate(draft["sentences"]):
            items.append({"id": f"draft:{draft['name']}:{n}", "sentence": sentence})
            labels[items[-1]["id"]] = "true" if ok else "wrong"
        groups.append((files, items))
    for p in json.loads((old / "coppie.json").read_text(encoding="utf-8"))["coppie"]:
        labels[f"pair:{p['id']}"] = "true" if p["etichetta"] == "coerente" else "wrong"
        source = f"# {p.get('documento_fonte') or 'Documento'}\n\n{p['fonte']}\n"
        groups.append(([("fonte.md", source.encode("utf-8"))], [{"id": f"pair:{p['id']}", "sentence": p["bozza"]}]))
    step = progress_printer("Old sentences", len(labels))
    for files, items in groups:
        check_group(checker, log, files, items, step)

    rows = [{**r, "label": labels[i]} for i, r in log.done.items()]
    sets = {name: [r for r in rows if r["id"].startswith(name)] for name in ("draft", "pair")}
    table, best = {}, None
    for t in THRESHOLDS:
        c = {name: count(part, t) for name, part in sets.items()}
        table[str(t)] = c
        allowed = all(x["both"][1] * 100 <= MAX_TRUE_STOPPED * x["v03"][1] for x in c.values())
        caught = sum(x["both"][0] for x in c.values())
        if allowed and (best is None or caught > best[1]):
            best = (t, caught)
    write_json(out / "tuning_table.json", table)
    print("\nOld data, approvals of the model stopped by the rule and the second check together (wrong, true):")
    for t in sorted(THRESHOLDS):
        print(f"  threshold {t:+.0f}  " + "  ".join(
            f"{name}s: {c['both'][0]}/{c['v03'][0]} wrong, {c['both'][1]}/{c['v03'][1]} true"
            for name, c in table[str(t)].items()))
    if best is None:
        raise SystemExit("No threshold keeps enough true sentences: the second check is rejected before the blind test.")
    write_json(out / "threshold.json", {**config, "threshold": best[0]})
    print(f"Frozen: threshold {best[0]:+.0f} in {out / 'threshold.json'}")


def keep_same(path: Path, config: dict) -> None:
    """A stopped measurement continues only with the same model, code, question and files."""
    if not path.exists():
        write_json(path, config)
        return
    before = json.loads(path.read_text(encoding="utf-8"))
    changed = [k for k in config if before.get(k) != config[k]]
    if changed:
        raise SystemExit(f"Changed since this test began: {', '.join(changed)}. Results already saved are not mixed "
                         "with new ones: use another output folder.")


def run(a: argparse.Namespace) -> None:
    out = a.output
    if not (out / "threshold.json").exists():
        raise SystemExit("The threshold is not frozen yet: run the 'tune' command first.")
    frozen = json.loads((out / "threshold.json").read_text(encoding="utf-8"))
    sentences = read_sentences(a.sentences)
    names = list(dict.fromkeys(s["document"] for s in sentences))
    missing = [n for n in names if not (a.documents / n).is_file()]
    if missing:
        raise SystemExit(f"Documents not found in {a.documents}: {', '.join(missing)}")
    data = {n: (a.documents / n).read_bytes() for n in names}
    checker = Checker(a.model)
    now = {"model": a.model, "digest": checker.digest, "setup": SC.setup_id(), "code": code_id()}
    changed = [k for k in now if frozen.get(k) != now[k]]
    if changed:
        raise SystemExit(f"Changed since the threshold was frozen: {', '.join(changed)}. Run 'tune' again elsewhere.")
    keep_same(out / "test_setup.json", {**frozen, "ollama": checker.engine.versione, "locale": LOCALE,
                                        "largest_window": LARGEST_WINDOW, "sentences": sha256(a.sentences.read_bytes()),
                                        "documents": {n: sha256(d) for n, d in data.items()}})
    write_json(out / "sentences.json", sentences)
    for r in range(1, RUNS + 1):
        log = Log(out / f"run_{r}.jsonl")
        step = progress_printer(f"Run {r} of {RUNS}", len(sentences))
        for n in names:
            check_group(checker, log, [(n, data[n])], [s for s in sentences if s["document"] == n], step)
    print("All three runs are done. Only now can the labels be opened, with the 'report' command.")


def load_runs(out: Path, sentences: list[dict]) -> list[dict[str, dict]]:
    runs = []
    for r in range(1, RUNS + 1):
        path = out / f"run_{r}.jsonl"
        done = Log(path).done if path.exists() else {}
        ready = all(s["id"] in done and ("margin" in done[s["id"]]
                                         or done[s["id"]]["stage"] not in SC.MODEL_APPROVAL_STAGES) for s in sentences)
        if not ready:
            raise SystemExit(f"Run {r} is not finished: the labels stay closed. Launch 'run' again to complete it.")
        runs.append(done)
    return runs


def report(a: argparse.Namespace) -> None:
    out = a.output
    if not (out / "test_setup.json").exists():
        raise SystemExit("No test was run in this folder.")
    setup = json.loads((out / "test_setup.json").read_text(encoding="utf-8"))
    sentences = json.loads((out / "sentences.json").read_text(encoding="utf-8"))
    runs = load_runs(out, sentences)                     # before the labels: they are opened only at the end
    labels, t = read_labels(a.labels, {s["id"] for s in sentences}), setup["threshold"]
    md = ["# Blind test: Defender rule and second check", "",
          f"Model `{setup['model']}`, threshold {t:+.0f}, {len(sentences)} sentences, {RUNS} runs.", ""]
    results, details = [], []
    for n, done in enumerate(runs, 1):
        rows = [{**done[s["id"]], **labels[s["id"]], "document": s["document"]} for s in sentences]
        c = count(rows, t)
        results.append(judge_run(c))
        exact = [r for r in rows if r["stage"] == "invariant_judge" and r["verdict"] == EP.VERDICT_VERIFIED]
        md += [f"## Run {n}", "", "| Stopped by | Wrong approvals | True approvals | Fisher p |", "|---|---|---|---|",
               f"| (v0.3 approved) | {c['v03'][0]} | {c['v03'][1]} | |"]
        for arm, title in (("rule", "Defender rule"), ("gate", "Second check"), ("both", "Both")):
            md.append(f"| {title} | {c[arm][0]} | {c[arm][1]} | {fisher(c[arm], c['v03']):.4f} |")
        md += ["", f"Results: {', '.join(f'{k} {v}' for k, v in results[-1].items())}.",
               f"Absent sentences approved by the model: {sum(r['label'] == 'absent' for r in in_scope(rows))}. "
               f"Approved by the code, outside this test: {sum(r['label'] != 'true' for r in exact)} wrong, "
               f"{sum(r['label'] == 'true' for r in exact)} true.", ""]
        for key, title in (("document", "Document"), ("type", "Error type"), ("stage", "Approval stage")):
            md += [f"| {title} | v0.3 wrong/true | Rule | Second check | Both |", "|---|---|---|---|---|"]
            for value in sorted({r[key] for r in in_scope(rows)}):
                part = count([r for r in rows if r[key] == value], t)
                md.append(f"| {value} | " + " | ".join(f"{part[x][0]}/{part[x][1]}"
                                                      for x in ("v03", "rule", "gate", "both")) + " |")
            md.append("")
        details.append(c)
    final = decide(results)
    words = {"pass": "CONFIRMED", "fail": "REJECTED", "inconclusive": "INCONCLUSIVE"}
    md[4:4] = [f"**Defender rule: {words[final['rule']]}. Second check: {words[final['second_check']]}.**", "",
               "Real drafts contain fewer errors than this test: in normal use a larger share of the stopped sentences "
               "will be true.", ""]
    (out / "report.md").write_text("\n".join(md), encoding="utf-8")
    write_json(out / "report.json", {"setup": setup, "counts": details, "results": results, "final": final,
                                     "labels": sha256(a.labels.read_bytes())})
    print("\n".join(md[4:7]), f"\nFull report: {out / 'report.md'}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    for name, fn, extra in (("tune", tune, ("old-data",)), ("run", run, ("documents", "sentences")),
                            ("report", report, ("labels",))):
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        s.add_argument("--output", type=Path, required=True)
        for e in extra:
            s.add_argument(f"--{e}", type=Path, required=True)
        if name != "report":
            s.add_argument("--model", default="qwen3.5:9b")
    a = p.parse_args()
    try:
        a.fn(a)
    except KeyboardInterrupt:
        raise SystemExit("\nStopped. Launch the same command to continue from here.") from None


if __name__ == "__main__":
    main()
