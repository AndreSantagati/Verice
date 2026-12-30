"""The second check of the approved sentences: it can only withdraw an approval, and is off until calibrated."""
import json
import math

import httpx
import pytest

from verice import epistemic as EP
from verice import motori
from verice.epistemic import second_check as SC

CLAIM = "Under REV-09, external gateway scans must include authenticated checks."


def _store(extra: str = "") -> EP.EpistemicStore:
    store = EP.EpistemicStore(":memory:")
    text = ("# Standard\n\nClause 5.1 (REV-09): Vulnerability scans on external gateways must include "
            "authenticated checks.\n\nClause 5.2: Reports are kept in the vault.\n\n" + extra)
    EP.compile_tier0(store, filename="standard.md", data=text.encode("utf-8"), finalize=True)
    return store


def _supported(_msgs, schema):
    assert "verdict" in schema["properties"]
    return json.dumps({"reasoning": "Clause 5.1 says so.", "evidence_id": "E1", "source_value": "x",
                       "claimed_value": "x", "verdict": "supported"})


def _tokens(a: float, b: float) -> list[dict]:
    return [{"token": "A", "logprob": math.log(a)}, {"token": " b", "logprob": math.log(b)},
            {"token": "Il", "logprob": -9.0}]


def _never(_msgs):
    raise AssertionError("the second check must not run here")


def test_margin_reads_both_letters_and_says_when_neither_is_there():
    assert SC.margin(_tokens(0.8, 0.2)) == pytest.approx(math.log(0.25))
    assert SC.margin([{"token": "B", "logprob": 0.0}]) > 10
    assert SC.margin([{"token": "Il", "logprob": -0.1}]) is None


@pytest.mark.parametrize("tokens, verdict, stage", [
    (_tokens(0.9, 0.1), EP.VERDICT_VERIFIED, "prosecutor_supported"),
    (_tokens(0.1, 0.9), EP.VERDICT_UNKNOWN, "second_check_withdrawn"),
    ([{"token": "Il", "logprob": -0.1}], EP.VERDICT_UNKNOWN, "second_check_withdrawn"),
])
def test_it_only_withdraws_approvals(tokens, verdict, stage):
    with _store() as store:
        res = EP.verify_claim(store, CLAIM, llm_call=_supported, second_check=EP.SecondCheck(lambda _m: tokens, 0.0))
        assert (res["verdict"], res["stage"]) == (verdict, stage)
        assert res["evidence_span_id"] and "Clause 5.1 says so." in res["reasoning"]


def test_an_engine_without_probabilities_changes_nothing_and_is_asked_once():
    asked = []
    check = EP.SecondCheck(lambda m: asked.append(m), 0.0)
    with _store() as store:
        events = list(EP.audit_draft_stream(store, f"{CLAIM}\n\n{CLAIM}", llm_call=_supported, second_check=check))
    assert [e["item"]["verdict"] for e in events if e["type"] == "claim_verdict"] == [EP.VERDICT_VERIFIED] * 2
    assert len(asked) == 1
    assert events[-1]["summary"]["second_check_active"] is False


def test_it_never_touches_what_the_code_or_the_analyst_decided():
    check = EP.SecondCheck(_never, 0.0)
    exact = "Clause 5.1 (REV-09): Vulnerability scans on external gateways must include authenticated checks."
    with _store() as store:
        res = EP.verify_claim(store, exact, llm_call=_supported, second_check=check)
        assert (res["verdict"], res["stage"]) == (EP.VERDICT_VERIFIED, "invariant_judge")
        first = EP.verify_claim(store, CLAIM, llm_call=_supported)
        store.record_human_judgment(fingerprint=first["fingerprint"], action="dismiss_false_positive")
        res = EP.verify_claim(store, CLAIM, llm_call=_supported, second_check=check)
        assert (res["verdict"], res["stage"]) == (EP.VERDICT_VERIFIED, "human_ledger")


def test_short_documents_are_read_whole_and_long_ones_around_the_passage():
    filler = "\n\n".join(f"Paragraph {i}: " + "words that fill the page " * 12 for i in range(200))
    with _store() as store:
        sid = EP.verify_claim(store, CLAIM, llm_call=_supported)["evidence_span_id"]
        assert "kept in the vault" in SC.source_text(store, sid)
    with _store(filler) as store:
        rows = store.db.execute("SELECT span_id, verbatim_masked FROM spans ORDER BY rowid").fetchall()
        sid, cited = next((r[0], r[1]) for r in rows if "Paragraph 100:" in r[1])
        read = SC.source_text(store, sid)
        assert cited in read and "Paragraph 99:" in read and "Paragraph 101:" in read
        assert "Clause 5.1" not in read and len(read) <= len(cited) + 2 * SC.AROUND_CHARS + 2


def test_a_smaller_window_reads_less():
    with _store("\n\n".join(f"Paragraph {i}: " + "x " * 200 for i in range(40))) as store:
        sid = store.db.execute("SELECT span_id FROM spans WHERE verbatim_masked LIKE '%Paragraph 39:%'").fetchone()[0]
        assert "Clause 5.1" in SC.source_text(store, sid)
        assert "Clause 5.1" not in SC.source_text(store, sid, max_chars=5000)


def test_it_is_off_for_every_model_until_measured(monkeypatch):
    assert SC.CALIBRATED == {}
    monkeypatch.setattr(SC, "CALIBRATED", {("abc", SC.setup_id()): 0.5})
    assert EP.calibrated_threshold("abc") == 0.5
    assert EP.calibrated_threshold("other") is None and EP.calibrated_threshold("") is None
    monkeypatch.setattr(SC, "SYSTEM_PROMPT", SC.SYSTEM_PROMPT + " ")
    assert EP.calibrated_threshold("abc") is None


def _engine(tipo: str, answer, seen: list):
    def reply(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return answer(seen[-1])
    return motori.Motore(tipo, tipo, "http://127.0.0.1:1"), httpx.Client(transport=httpx.MockTransport(reply))


TOP = [{"token": "A", "logprob": -0.1}, {"token": "B", "logprob": -2.5}]


def test_ollama_returns_the_first_token_alternatives_only_on_request():
    def answer(body):
        lp = {"logprobs": [{"token": "A", "logprob": -0.1, "top_logprobs": TOP}]} if body.get("logprobs") else {}
        rows = [{"message": {"content": "A"}, **lp}, {"message": {"content": ""}, "done": True, "done_reason": "length"}]
        return httpx.Response(200, text="\n".join(map(json.dumps, rows)))
    seen = []
    m, c = _engine("ollama", answer, seen)
    _, fine = motori.chat_completa(m, "x", [{"role": "user", "content": "?"}], client=c, top_logprobs=20)
    assert fine["primo_token"] == TOP and (seen[0]["logprobs"], seen[0]["top_logprobs"]) == (True, 20)
    # `logprobs` alone keeps doing nothing with Ollama: the risk report relies on it
    _, fine = motori.chat_completa(m, "x", [{"role": "user", "content": "?"}], client=c, logprobs=True)
    assert "primo_token" not in fine and "logprobs" not in seen[1]


def test_openai_engines_return_them_or_say_they_cannot():
    def answer(body):
        if "top_logprobs" in body and body["model"] == "refuses":
            return httpx.Response(400, json={"error": {"message": "logprobs is not supported"}})
        lp = {"logprobs": {"content": [{"token": "A", "logprob": -0.1, "top_logprobs": TOP}]}} if "logprobs" in body else {}
        row = {"choices": [{"delta": {"content": "A"}, "finish_reason": "length", **lp}]}
        return httpx.Response(200, text=f"data: {json.dumps(row)}\n\ndata: [DONE]\n\n")
    seen = []
    m, c = _engine("openai", answer, seen)
    _, fine = motori.chat_completa(m, "x", [{"role": "user", "content": "?"}], client=c, top_logprobs=20)
    assert fine["primo_token"] == TOP and "confidenza" not in fine
    _, fine = motori.chat_completa(m, "refuses", [{"role": "user", "content": "?"}], client=c, top_logprobs=20)
    assert fine["primo_token"] is None and "top_logprobs" not in seen[-1]


@pytest.mark.parametrize("calibrated", [False, True])
def test_the_audit_page_uses_it_only_with_a_calibrated_model(tmp_path, monkeypatch, calibrated):
    from fastapi.testclient import TestClient

    from verice import server

    engine = motori.Motore("ollama", "Ollama", "http://127.0.0.1:1", ["m:1"], digests={"m:1": "abc"})
    asked = []

    def chat_stream(_engine, _model, messages, **kw):
        asked.append(kw)
        if kw.get("top_logprobs"):
            yield {"tipo": "fine", "primo_token": _tokens(0.1, 0.9)}
            return
        yield {"tipo": "testo", "testo": _supported(messages, kw["schema"])}
        yield {"tipo": "fine"}

    if calibrated:
        monkeypatch.setattr(SC, "CALIBRATED", {("abc", SC.setup_id()): 0.0})
    monkeypatch.setattr(server, "chat_stream", chat_stream)
    app = server.crea_app(
        tmp_path / "dati", scopri_motori=lambda: [engine], docker=False, info=lambda *_: {},
        rileva_kv=lambda: {"tipo": "f16"},
        rileva_hardware=lambda: {"sistema": "Linux", "cpu": "x", "thread": 8, "ram_gib": 16.0, "ram_libera_gib": 8.0,
                                 "gpu": [], "memoria_unificata": False, "disco_libero_gib": 100.0})
    client = TestClient(app, base_url="http://127.0.0.1", headers={"X-Verice": "1"})
    pid = client.post("/api/progetti", json={"nome": "P"}).json()["id"]
    text = b"# Standard\n\nClause 5.1 (REV-09): Vulnerability scans on external gateways must include authenticated checks.\n"
    assert client.post(f"/api/progetti/{pid}/file", content=text, headers={
        "Content-Type": "application/octet-stream", "X-File-Name": "standard.md"}).status_code == 200
    answer = client.post(f"/api/epistemic/{pid}/audit", json={
        "draft_text": CLAIM, "modello": "m:1", "motore_tipo": "ollama", "motore_url": "http://127.0.0.1:1"}).text
    done = [json.loads(x[5:]) for x in answer.split("\n\n") if x.startswith("data:")][-1]
    assert done["summary"]["second_check_active"] is calibrated
    assert done["results"][0]["stage"] == ("second_check_withdrawn" if calibrated else "prosecutor_supported")
    assert [k.get("max_token") for k in asked] == ([420, 1] if calibrated else [420])
    assert len({k["finestra"] for k in asked}) == 1
