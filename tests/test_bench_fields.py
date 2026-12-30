"""The developers' test bench: reading answers, rules, protection of private material. No model, no network."""
import importlib.util
import json
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bench_fields", RADICE / "scripts" / "bench_fields.py")
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)

ITEM = {"id": "1", "question": "?", "accept": ["1200", "8 hours"], "reject": ["30"]}


@pytest.mark.parametrize("reply,outcome", [
    ("Because of art. 3.\nANSWER: 1,200 euros", "right"), ("**ANSWER:** 1.200", "right"), ("ANSWER: 1 200", "right"),
    ("answer: Eight or 8 hours [S12]", "right"), ("ANSWER: 11200", "error"), ("ANSWER: 1200.5", "error"),
    ("ANSWER: 30 or 1200", "error"), ("ANSWER: 1200\nANSWER: 7", "error"), ("ANSWER: NOT SURE", "unsure"),
    ("**ANSWER: Not sure.**", "unsure"), ("It is 1200.", "unreadable"), ("ANSWER:", "unreadable"), ("", "unreadable")])
def test_question_marking(reply, outcome):
    assert B.mark_question(ITEM, reply)[0] == outcome


def test_an_answer_that_is_not_in_the_documents_must_be_declined():
    absent = {"id": "1", "question": "?", "accept": []}
    assert B.mark_question(absent, "ANSWER: NOT SURE")[0] == "right"
    assert B.mark_question(absent, "ANSWER: AES-256")[0] == "error"


def test_review_marking():
    expected = {("true", "SUPPORTED"): "right", ("true", "WRONG"): "error", ("true", "NOT SURE"): "unsure",
                ("wrong", "WRONG"): "right", ("wrong", "SUPPORTED"): "error", ("wrong", "NOT SURE"): "unsure",
                ("absent", "NOT SURE"): "right", ("absent", "SUPPORTED"): "error", ("absent", "WRONG"): "error",
                ("true", None): "unreadable"}
    for (label, verdict), outcome in expected.items():
        assert B.mark_review({"label": label}, verdict) == outcome
    assert B.read_verdicts("1: SUPPORTED\n**2.** wrong\n- 4: Not sure", 4) == ["SUPPORTED", "WRONG", None, "NOT SURE"]


def test_audit_verdicts_are_joined_back_to_the_sentence():
    s = "Backups run every day, and copies are kept for 90 days."
    def claims(*v):
        return [{"claim": c, "verdict": x} for c, x in zip(["Backups run every day", "copies are kept for 90 days."], v)]
    assert B.audit_verdict(s, claims("VERIFIED", "VERIFIED")) == "SUPPORTED"
    assert B.audit_verdict(s, claims("VERIFIED", "COVERAGE_UNKNOWN")) == "NOT SURE"
    assert B.audit_verdict(s, claims("VERIFIED", "CONFIRMED_CONFLICT")) == "WRONG"
    assert B.audit_verdict(s, [{"claim": "Another sentence altogether.", "verdict": "VERIFIED"}]) is None


def _task(tid="a", **changes):
    return {"id": tid, "field": "documents", "kind": "question", "size": "small", "language": "en", "material": "invented",
            "files": [{"name": "a.md", "text": "x"}], "items": [ITEM]} | changes


def _folder(tmp_path, *tasks):
    d = tmp_path / "tasks"
    d.mkdir(exist_ok=True)
    for t in tasks:
        (d / f"{t['id']}.json").write_text(json.dumps(t), encoding="utf-8")
    return d


@pytest.mark.parametrize("changes", [{"material": "private"}, {"material": None}, {"kind": "x"}, {"items": []},
                                     {"items": [ITEM, ITEM]}, {"files": [{"name": "s", "path": "../secret.txt"}]}])
def test_bad_or_undeclared_tasks_are_refused(tmp_path, changes):
    (tmp_path / "secret.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit):
        B.load_tasks(_folder(tmp_path, _task(**changes)))


def test_nothing_goes_online_without_the_option(tmp_path, monkeypatch):
    monkeypatch.setattr(B.subprocess, "run", lambda *a, **k: pytest.fail("a cloud tool was started"))
    d = _folder(tmp_path, _task())
    with pytest.raises(SystemExit, match="allow-cloud"):
        B.main(["run", "--tasks", str(d), "--out", str(tmp_path / "o"), "--arm", "claude:x"])


def test_run_keeps_what_is_done_and_repeats_what_changed(tmp_path, monkeypatch):
    calls = []

    class Fake:
        served = "fake"

        def __init__(self, *a): pass
        def close(self): pass
        def __call__(self, prompt):
            calls.append(prompt)
            if len(calls) == 2:
                raise RuntimeError("quota")
            return "ANSWER: 1200"

    monkeypatch.setattr(B, "Cloud", Fake)
    d, out = _folder(tmp_path, _task("a"), _task("b")), tmp_path / "o"
    args = ["run", "--tasks", str(d), "--out", str(out), "--arm", "claude:x", "--allow-cloud"]
    assert B.main(args) == 1 and len(calls) == 2                # the second task failed, the first is kept
    assert B.main(args) == 0 and len(calls) == 3
    assert B.main(args) == 0 and len(calls) == 3
    _folder(tmp_path, _task("a", files=[{"name": "a.md", "text": "changed"}]))
    assert B.main(args) == 0 and len(calls) == 4


def _rows(right, error, unsure=0, wait=10.0):
    return {"items": [{"outcome": o} for o, n in (("right", right), ("error", error), ("unsure", unsure)) for _ in range(n)], "wait_s": wait}


def test_rules():
    assert [B.bar_for(a) for a in ("verice:qwen3.5:4b", "verice:qwen3.5:9b", "bare:gemma4:12b", "verice:qwen3.8:27b-q4_K_M",
                                   "verice:gemma4:e4b", "verice:gpt-oss")] == [0.75, 0.80, 0.80, 0.90, 0.75, 0.80]
    tasks, ref = [{"size": "small"}] * 10, [_rows(10, 0)] * 10
    d = B.judge(tasks, "verice:qwen3.5:9b", [_rows(9, 0, 1)] * 10, ref)
    assert (d["quality"], d["errors_ok"], d["time_ok"]) == ("met", True, True) and d["share"] == pytest.approx(0.9)
    assert B.judge(tasks, "verice:qwen3.5:9b", [_rows(7, 0, 3)] * 10, ref)["quality"] == "not met"
    assert B.judge(tasks, "verice:qwen3.5:9b", [_rows(10, 0)] * 5 + [_rows(6, 0, 4)] * 5, ref)["quality"] == "inconclusive"
    assert B.judge(tasks, "verice:qwen3.5:9b", [_rows(9, 1)] * 10, ref)["errors_ok"] is False
    slow = B.judge(tasks, "verice:qwen3.5:9b", [_rows(9, 0, 1, wait=299)] * 10, ref)
    assert slow["time_ok"] is True and slow["slower"] > 3        # the ratio is shown, the fixed limit decides
    assert B.judge(tasks, "verice:qwen3.5:9b", [_rows(9, 0, 1, wait=299) | {"files_s": 2}] * 10, ref)["time_ok"] is False
    assert B.judge(tasks, "verice:qwen3.5:9b", [_rows(9, 0, 1, wait=301)] * 10, [_rows(10, 0, wait=299)] * 10)["time_ok"] is False
    assert B.judge(tasks[:7], "verice:qwen3.5:9b", [_rows(9, 0, 1)] * 7, ref[:7])["quality"] == "rehearsal"


def test_results_of_older_code_are_shown_as_such_and_run_again(tmp_path, capsys):
    tasks, out = B.load_tasks(_folder(tmp_path, _task())), tmp_path / "o"
    for arm, code in (("claude:x", "old"), ("verice:qwen3.5:9b", "old")):
        path = B.result_path(out, arm, tasks[0])
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"served": arm, "task": tasks[0]["hash"], "code": code, **_rows(1, 0)}), encoding="utf-8")
    assert "Verice code: old; NOT the current one" in B.report(tasks, out, ["claude:x", "verice:qwen3.5:9b"], "claude:x")
    assert B.result(out, "verice:qwen3.5:9b", tasks[0], "new") is None and B.result(out, "claude:x", tasks[0], "new")


def test_rehearsal_tasks_are_valid():
    assert len(B.load_tasks(RADICE / "docs" / "misure" / "campi" / "prova")) == 3
