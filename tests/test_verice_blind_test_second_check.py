"""The blind test script: labels stay out until the end, and the frozen rules are applied as written."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import blind_test_second_check as B  # noqa: E402


def _counts(v03, rule, gate, both):
    return {"v03": v03, "rule": rule, "gate": gate, "both": both}


def test_a_sentences_file_with_any_other_column_is_refused_without_showing_it(tmp_path):
    f = tmp_path / "s.json"
    f.write_text(json.dumps([{"id": "1", "document": "a.pdf", "sentence": "x", "label": "SECRET"}]), "utf-8")
    with pytest.raises(SystemExit) as e:
        B.read_sentences(f)
    assert "label" in str(e.value) and "SECRET" not in str(e.value)
    f = tmp_path / "s.csv"
    f.write_text("ID;Documento;Frase\n1;a.pdf;Prima, frase\n2;a.pdf;Seconda\n", "utf-8")
    assert B.read_sentences(f)[0] == {"id": "1", "document": "a.pdf", "sentence": "Prima, frase"}


def test_the_labels_must_be_about_the_same_sentences(tmp_path):
    f = tmp_path / "l.json"
    f.write_text(json.dumps([{"id": "1", "label": "Absent", "error_type": "none", "quote": "q"}]), "utf-8")
    assert B.read_labels(f, {"1"}) == {"1": {"label": "absent", "type": "none"}}
    with pytest.raises(SystemExit):
        B.read_labels(f, {"1", "2"})


def test_only_the_approvals_of_the_model_are_counted():
    rows = [
        {"stage": "prosecutor_supported", "label": "wrong", "margin": 1.0},
        {"stage": "prosecutor_supported", "label": "true", "margin": -3.0},
        {"stage": "prosecutor_supported", "label": "absent", "margin": None},       # neither A nor B: to check
        {"stage": "defender_falsified_alarm", "label": "wrong", "margin": -3.0},
        {"stage": "invariant_judge", "label": "wrong"},
        {"stage": "defender_confirmed", "label": "wrong"},
    ]
    assert B.count(rows, 0.0) == _counts([3, 1], [1, 0], [2, 0], [3, 0])


@pytest.mark.parametrize("counts, expected", [
    (_counts([10, 100], [5, 5], [5, 7], [8, 7]), ("pass", "pass", "pass")),          # exactly at every limit
    (_counts([10, 100], [5, 5], [5, 8], [8, 8]), ("pass", "fail", "fail")),          # over 7% of the true ones
    (_counts([10, 100], [5, 0], [4, 0], [7, 0]), ("pass", "fail", "fail")),          # only 2 more; alone under half
    (_counts([10, 100], [5, 1], [5, 1], [8, 5]), ("pass", "fail", "pass")),          # the extra stops are mostly true
    (_counts([10, 100], [4, 0], [5, 0], [9, 0]), ("inconclusive", "pass", "pass")),  # the rule stops fewer than 5
    (_counts([10, 100], [2, 3], [5, 0], [6, 3]), ("fail", "pass", "pass")),
    (_counts([9, 100], [5, 0], [9, 0], [9, 0]), ("inconclusive",) * 3),
    (_counts([10, 74], [5, 0], [9, 0], [9, 0]), ("inconclusive",) * 3),
])
def test_the_rules_of_one_run(counts, expected):
    r = B.judge_run(counts)
    assert (r["rule"], r["check_with_rule"], r["check_alone"]) == expected


def test_two_equal_runs_decide_and_without_the_rule_the_check_is_judged_alone():
    def one(rule, both, alone):
        return {"rule": rule, "check_with_rule": both, "check_alone": alone}
    assert B.decide([one("pass", "fail", "pass")] * 2 + [one("fail", "pass", "pass")]) == {
        "rule": "pass", "second_check": "fail"}
    assert B.decide([one("fail", "fail", "pass")] * 3) == {"rule": "fail", "second_check": "pass"}
    assert B.decide([one("pass", "pass", "pass"), one("fail", "pass", "fail"), one("inconclusive", "pass", "fail")]) == {
        "rule": "inconclusive", "second_check": "fail"}


def test_fisher():
    assert B.fisher([2, 0], [2, 2]) == pytest.approx(1 / 6)
    assert B.fisher([0, 0], [2, 2]) == 1


def test_a_stopped_run_continues_and_a_changed_one_does_not(tmp_path):
    f = tmp_path / "run_1.jsonl"
    B.Log(f).add({"id": "1", "stage": "prosecutor_supported"})
    with f.open("ab") as h:
        h.write(b'{"id": "2", "sta')
    log = B.Log(f)
    assert set(log.done) == {"1"}
    log.add({"id": "1", "margin": -1.0})
    assert B.Log(f).done == {"1": {"id": "1", "stage": "prosecutor_supported", "margin": -1.0}}
    B.keep_same(tmp_path / "c.json", {"model": "a"})
    B.keep_same(tmp_path / "c.json", {"model": "a"})
    with pytest.raises(SystemExit):
        B.keep_same(tmp_path / "c.json", {"model": "b"})


def test_the_labels_stay_closed_until_the_three_runs_are_complete(tmp_path):
    sentences = [{"id": "1", "document": "a.pdf", "sentence": "x"}]
    for r in (1, 2, 3):
        B.Log(tmp_path / f"run_{r}.jsonl").add({"id": "1", "stage": "prosecutor_supported"})
    with pytest.raises(SystemExit):
        B.load_runs(tmp_path, sentences)                 # the second check is still missing
    for r in (1, 2, 3):
        B.Log(tmp_path / f"run_{r}.jsonl").add({"id": "1", "margin": 0.5})
    assert len(B.load_runs(tmp_path, sentences)) == 3
