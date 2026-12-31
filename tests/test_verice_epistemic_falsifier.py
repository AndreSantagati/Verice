"""Tests for Verice v0.3 3-Stage Falsification Engine (Human Ledger -> Invariant Judge -> Prosecutor/Defender)."""
import json

import httpx
import pytest

from verice import epistemic as EP
from verice import i18n, motori
from verice.epistemic import falsifier as F


def _compiled_store() -> EP.EpistemicStore:
    store = EP.EpistemicStore(":memory:")
    csv_data = (
        "Control_ID,Title,Threshold,Frequency,Status,Owner\n"
        "CT-01,Log Retention,90 days,Continuous,Enabled,SecOps\n"
        "CT-02,Incident Triage,4 hours,Daily,Enabled,SOC\n"
        "CT-03,Key Rotation,1 week,Weekly,Enabled,IAM\n"
        "CT-04,Legacy Telnet,0 hours,Continuous,Disabled,NetOps\n"
    ).encode("utf-8")
    prose_data = (
        "# Security Operations Standard\n\n"
        "Clause 5.1 (REV-09): Vulnerability scans on external gateways must include authenticated checks "
        "and archive signed evidence packages in the vault.\n\n"
        "# Annex B — Exceptions\n"
        "Waiver EX-12 waives CT-03 for offline HSM root keys, permitting annual rotation.\n"
    ).encode("utf-8")
    EP.compile_tier0(store, filename="controls_matrix.csv", data=csv_data, finalize=False)
    EP.compile_tier0(store, filename="secops_standard.md", data=prose_data, finalize=True)
    return store


def test_invariant_judge_verifies_unit_equivalences_and_catches_real_mismatches_with_zero_llm_calls():
    def forbid_llm(*_a):
        raise AssertionError("Invariant Judge should resolve canonical unit/date checks with 0 LLM calls!")

    with _compiled_store() as store:
        # 240 minutes == 4 hours -> VERIFIED in 0 LLM calls
        v1 = EP.verify_claim(store, "Control CT-02 Incident Triage threshold is 240 minutes.", llm_call=forbid_llm)
        assert v1["verdict"] == EP.VERDICT_VERIFIED and v1["stage"] == "invariant_judge"

        # 7 days == 1 week -> VERIFIED in 0 LLM calls
        v2 = EP.verify_claim(store, "Control CT-03 Key Rotation threshold is 7 days.", llm_call=forbid_llm)
        assert v2["verdict"] == EP.VERDICT_VERIFIED and v2["stage"] == "invariant_judge"

        # "runs every" is not in the source: the equal value alone is not enough, the model has to read it
        v3 = EP.verify_claim(store, "Control CT-03 Key Rotation runs every 7 days.")
        assert v3["verdict"] == EP.VERDICT_UNKNOWN and v3["stage"] == "deterministic_only"

        # 48 hours != 4 hours -> CONFIRMED_CONFLICT in 0 LLM calls
        c1 = EP.verify_claim(store, "Control CT-02 Incident Triage threshold is 48 hours.", llm_call=forbid_llm)
        assert c1["verdict"] == EP.VERDICT_CONFLICT and c1["stage"] == "invariant_judge"
        assert c1["evidence_span_id"] == "T1:r2"

        # Enabled vs Disabled status conflict -> CONFIRMED_CONFLICT in 0 LLM calls
        c2 = EP.verify_claim(store, "Control CT-04 Legacy Telnet status is Enabled.", llm_call=forbid_llm)
        assert c2["verdict"] == EP.VERDICT_CONFLICT and c2["stage"] == "invariant_judge"


def test_adversarial_defender_kills_sycophantic_omission_false_alarms_and_keeps_true_contradictions():
    calls = []

    def sycophantic_prosecutor_honest_defender(messages, schema):
        calls.append(schema)
        user_msg = messages[-1]["content"]
        # Prosecutor call (has 'verdict' in schema)
        if "e_verdict" in schema.get("properties", {}):
            # Simulates v0.2's 42% false-positive problem: Prosecutor nitpicks a valid summary for omitting vault details!
            return json.dumps({
                "reasoning": "Draft omits that evidence packages must be signed in the vault.",
                "evidence_id": "E1",
                "source_value": "authenticated checks and archive signed evidence packages",
                "claimed_value": "authenticated checks",
                "verdict": "contradicted",
            })
        # Defender call (has 'ruling' in schema)
        if "without authenticated checks" in user_msg:
            return json.dumps({
                "reasoning": "Draft explicitly claims unauthenticated scans are sufficient, contradicting Clause 5.1.",
                "ruling": "TRUE_CONTRADICTION",
            })
        return json.dumps({
            "reasoning": "Omitting secondary archival detail is not a contradiction; draft statement is accurate.",
            "ruling": "COMPATIBLE_OR_OMISSION",
        })

    with _compiled_store() as store:
        # Case A: accurate summary -> the Prosecutor cries wolf and the Defender withdraws the alarm. Two readings
        # that disagree are not a proof: no conflict, but no approval either.
        res_ok = EP.verify_claim(
            store,
            "Under REV-09, external gateway vulnerability scans must include authenticated checks.",
            llm_call=sycophantic_prosecutor_honest_defender,
        )
        assert res_ok["verdict"] == EP.VERDICT_UNKNOWN
        assert res_ok["defender_suppressed"] is True
        assert res_ok["stage"] == "defender_falsified_alarm"
        assert res_ok["reasoning"].startswith("To check:") and "archival detail" in res_ok["reasoning"]

        # Case B: Genuine factual contradiction -> Defender confirms TRUE_CONTRADICTION!
        res_bad = EP.verify_claim(
            store,
            "Under REV-09, external gateway vulnerability scans run without authenticated checks.",
            llm_call=sycophantic_prosecutor_honest_defender,
        )
        assert res_bad["verdict"] == EP.VERDICT_CONFLICT
        assert res_bad["defender_suppressed"] is False
        assert res_bad["stage"] == "defender_confirmed"


def test_human_epistemic_ledger_persists_dismissals_and_confirmations():
    with _compiled_store() as store:
        first = EP.verify_claim(store, "Control CT-01 Log Retention threshold is 30 days.")
        assert first["verdict"] == EP.VERDICT_CONFLICT
        fp = first["fingerprint"]

        # Analyst dismisses this conflict (e.g. dev environment exception)
        store.record_human_judgment(
            fingerprint=fp,
            action="dismiss_false_positive",
            note="Dev environment covered by separate retention policy",
            claim_preview=first["claim"],
            span_id=first["evidence_span_id"],
        )

        second = EP.verify_claim(store, "Control CT-01 Log Retention threshold is 30 days.")
        assert second["verdict"] == EP.VERDICT_VERIFIED
        assert second["stage"] == "human_ledger"
        assert second["defender_suppressed"] is True


def test_a_different_limit_is_never_approved_because_the_source_satisfies_it_too():
    store = EP.EpistemicStore(":memory:")
    EP.compile_tier0(store, filename="access.md", finalize=True, data=(
        "# Access policy\n\nPasswords are at least 14 characters long. Accounts of people who leave the company are "
        "disabled within 24 hours, and shared folders are reviewed by their owner.\n").encode("utf-8"))

    def verdict(claim, ruling="COMPATIBLE_OR_OMISSION", locale="en"):
        calls = []

        def llm(messages, schema):
            calls.append(messages)
            if "e_verdict" in schema["properties"]:
                return json.dumps({"reasoning": "14 satisfies it", "evidence_id": "E1", "source_value": "at least 14 characters",
                                   "claimed_value": "x", "verdict": "supported"})
            return json.dumps({"reasoning": "ok", "ruling": ruling})
        r = EP.verify_claim(store, claim, llm_call=llm, locale=locale)
        return r["verdict"], len(calls), r["reasoning"]

    for claim in ("Passwords must have at least 12 characters.", "Leavers' accounts are disabled within 48 hours."):
        v, calls, why = verdict(claim)
        assert (v, calls) == ("COVERAGE_UNKNOWN", 2) and why.startswith("To check: the source gives another value")
        assert verdict(claim, locale="it")[2].startswith("Da controllare: qui la fonte dà un altro valore")
        assert verdict(claim, ruling="TRUE_CONTRADICTION")[0] == "CONFIRMED_CONFLICT"
    # The same value in other words, a value the source does not measure, and no value at all: one reading is enough
    for claim in ("Leavers' accounts are disabled within one day.", "Leavers' accounts are disabled within 24 hours, under article 7.",
                  "Folders that are shared get a review by the owner."):
        assert verdict(claim)[:2] == ("VERIFIED", 1), claim
    store.close()


# ── several claims checked together ─────────────────────────────────────────

def _many_claims(n: int = 9) -> tuple[bytes, str]:
    lines = [f"The archive number {i} of the northern office is opened by the local keeper." for i in range(n)]
    return "\n\n".join(lines).encode(), "\n".join(f"- {x}" for x in lines)


def test_claims_are_checked_together_and_come_out_in_the_order_of_the_draft():
    import threading
    import time
    source, draft = _many_claims()
    lock, now, most = threading.Lock(), [0], [0]

    def model(msgs, schema):
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.02 if "number 0" in msgs[1]["content"].split("EVIDENCE")[0] else 0.005)
        with lock:
            now[0] -= 1
        return json.dumps({"reasoning": "ok", "evidence_id": "E1", "source_value": "", "claimed_value": "", "verdict": "supported"})

    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="a.txt", data=source)
        events = list(EP.audit_draft_stream(s, draft, llm_call=model))
    items = [e["item"]["claim"] for e in events if e["type"] == "claim_verdict"]
    assert len(items) == 9 and [int(x.split("number ")[1].split()[0]) for x in items] == list(range(9))
    assert [e["type"] for e in events[:4]] == ["progress", "claim_verdict"] * 2
    assert 1 < most[0] <= 4


def test_stopping_an_audit_starts_no_other_check_and_leaves_none_running():
    import threading
    source, draft = _many_claims()
    stop, calls = threading.Event(), []

    def model(msgs, schema):
        calls.append(1)
        stop.set()
        return json.dumps({"reasoning": "ok", "evidence_id": "E1", "source_value": "", "claimed_value": "", "verdict": "supported"})

    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="a.txt", data=source)
        summary = list(EP.audit_draft_stream(s, draft, llm_call=model, should_stop=stop.is_set))[-1]["summary"]
        assert len(calls) <= 4 and summary["claims_unchecked"] >= 5
    assert not [t for t in threading.enumerate() if t.name.startswith("audit") and t.is_alive()]


def test_an_act_cited_with_another_number_or_year_is_not_approved():
    source = b"The safety papers required by legislative decree no. 81/2008 are kept on the building site."

    def model(msgs, schema):
        if "b_ruling" in schema["properties"]:
            return json.dumps({"reasoning": "another year", "ruling": "TRUE_CONTRADICTION"})
        return json.dumps({"reasoning": "ok", "evidence_id": "E1", "source_value": "", "claimed_value": "", "verdict": "supported"})

    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="a.txt", data=source)
        verdict = lambda act: EP.verify_claim(
            s, f"The safety papers required by {act} are kept on the building site.", llm_call=model)["verdict"]
        assert verdict("legislative decree no. 81/2006") == "CONFIRMED_CONFLICT"
        assert verdict("legislative decree no. 81/2008") == "VERIFIED"
        assert verdict("the law") == "VERIFIED"


def test_an_answer_cut_halfway_never_becomes_a_verdict():
    source = b"The keys of the northern office are held by the local keeper."
    claim = "The keys of the northern office are held by the night guard."
    cut = '{"reasoning": "The source says the keys are held by'
    first = json.dumps({"reasoning": "another person", "evidence_id": "E1", "source_value": "local keeper",
                        "claimed_value": "night guard", "verdict": "contradicted"})
    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="a.txt", data=source)
        a = EP.verify_claim(s, claim, llm_call=lambda m, sc: cut)
        b = EP.verify_claim(s, claim, llm_call=lambda m, sc: cut if "ruling" in sc["properties"] else first, locale="it")
    assert (a["verdict"], a["stage"]) == ("COVERAGE_UNKNOWN", "prosecutor_unreadable") and "did not finish" in a["reasoning"]
    assert (b["verdict"], b["stage"]) == ("COVERAGE_UNKNOWN", "defender_unreadable") and "non ha finito" in b["reasoning"]


@pytest.mark.parametrize("sentence", [
    "The site keeps the safety papers required by legislative decree n. 81/2006.",
    "The variation is worth 500.00 euro under article 7 bis of D.Lgs. 267/2000.",
    "Come stabilito dalla DGR n. 2037/2015 e dalle norme del D.Lgs. 42/2004, serve il parere.",
    "Per la conservazione l'art. 5 del regolamento richiede il parere del Ministero.",
    "Holdings of cash and U.S. Treasury Bills stay above 30 billion dollars.",
    "On February 24, 2024, Marc D. Hamburg signed the annual report as Dr. Smith asked.",
    "The valve must comply with Reg. 2016/679 and with No. 12 of the annex."])
def test_an_abbreviation_does_not_cut_a_claim(sentence):
    assert [c["text"] for c in EP.scan_draft(sentence, every_statement=True)[0]] == [sentence]


@pytest.mark.parametrize("text", [
    "The office opens at 9 every day. 20 people work there all year.",
    "The keeper holds the only key. The guard holds no key at all.",
    "La risposta del gestore è stata positiva. Il contratto dura 24 mesi in tutto."])
def test_two_real_sentences_are_still_two_claims(text):
    assert len(EP.scan_draft(text, every_statement=True)[0]) == 2


def test_an_act_absent_from_everything_the_model_read_is_not_approved():
    # Two blocks, as in a PDF: the one the model quotes stops just before the number of the act
    source = (b"The building site keeps a copy of the safety coordination papers for every inspection of the works.\n\n"
              b"The safety coordination papers are those of legislative decree no. 81/2008 on every building site.")

    def model(msgs, schema):
        if "b_ruling" in schema["properties"]:
            return json.dumps({"reasoning": "same papers", "ruling": "COMPATIBLE_OR_OMISSION"})
        quoted = next(e for e in schema["properties"]["b_evidence_id"]["enum"]
                      if e and "for every inspection" in msgs[1]["content"].split(f"[{e}]", 1)[1].split("\n[E", 1)[0])
        return json.dumps({"reasoning": "ok", "evidence_id": quoted, "source_value": "", "claimed_value": "", "verdict": "supported"})

    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="a.txt", data=source)
        verdict = lambda year: EP.verify_claim(
            s, f"The building site keeps the safety coordination papers of legislative decree no. 81/{year}.", llm_call=model)
        assert verdict(2006)["verdict"] == "COVERAGE_UNKNOWN" and verdict(2006)["stage"] == "defender_falsified_alarm"
        assert F._unseen_act("decree no. 81/2006", "decree no. 81/2008") and not F._unseen_act("decree no. 81/2006", "no act here")


def _server(kind, lines, status=200):
    """The real client code against a simulated engine that answers with these lines."""
    engine = motori.Motore(kind, kind, "http://127.0.0.1:11434", ["m"])
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, text="\n".join(lines) + "\n")))

    def call(msgs, schema):
        with_text = motori.chat_stream(engine, "m", msgs, schema=schema, client=client)
        return "".join(e["testo"] for e in with_text if e["tipo"] == "testo")
    return call


# As Ollama answers when a model repeats itself without end (seen with gemma4:26b)
STUCK = {
    "ollama": ['{"message": {"content": "{\\"reasoning\\": \\"the the the"}, "done": false}',
               '{"error": "prediction aborted, token repeat limit reached"}'],
    "openai": ['data: {"choices": [{"delta": {"content": "the the the"}}]}', "",
               'data: {"error": {"message": "prediction aborted, token repeat limit reached"}}', ""]}


@pytest.mark.parametrize("kind", ["ollama", "openai"])
@pytest.mark.parametrize("step", ["first reading", "second reading"])
def test_an_answer_the_engine_breaks_off_leaves_only_its_own_sentence_to_check(kind, step):
    source = (b"The keys of the northern office are held by the local keeper.\n\n"
              b"The southern warehouse is inspected by the fire brigade every spring.\n\n"
              b"The visitors of the museum leave their bags in the cloakroom.")
    draft = ("The northern office has its keys held by the night guard. "
             "The fire brigade inspects the southern warehouse every spring. "
             "Bags are left in the cloakroom by the visitors of the museum.")
    stuck = _server(kind, STUCK[kind])

    def model(msgs, schema):
        second, keys = "b_ruling" in schema["properties"], "night guard" in msgs[-1]["content"]
        if keys and second == (step == "second reading"):
            return stuck(msgs, schema)
        return json.dumps({"reasoning": "ok", "evidence_id": "E1", "source_value": "local keeper" if keys else "",
                           "claimed_value": "", "verdict": "contradicted" if keys else "supported"})

    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="a.txt", data=source)
        events = list(EP.audit_draft_stream(s, draft, llm_call=model))
    verdicts = [e["item"] for e in events if e["type"] == "claim_verdict"]
    assert [v["verdict"] for v in verdicts] == ["COVERAGE_UNKNOWN", "VERIFIED", "VERIFIED"]
    assert "did not finish" in verdicts[0]["reasoning"]
    assert events[-1]["type"] == "complete" and events[-1]["summary"]["claims_unchecked"] == 0


@pytest.mark.parametrize("kind", ["ollama", "openai"])
def test_an_engine_that_refuses_the_request_is_an_error_not_a_sentence_to_check(kind):
    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="a.txt", data=b"The keys of the northern office are held by the local keeper.")
        with pytest.raises(RuntimeError, match="HTTP 500"):
            EP.verify_claim(s, "The northern office has its keys held by the night guard.",
                            llm_call=_server(kind, ["model failed to load"], status=500))


LEADERS = (b"Business returns " + b". " * 40 + b"28 percent of all the returns filed.\n\n"
           b"Signature of the taxpayer ____________________ on every return filed.")
SUPPORTED = json.dumps({"reasoning": "ok", "evidence_id": "E1", "source_value": "", "claimed_value": "", "verdict": "supported"})


def test_the_model_never_reads_long_rows_of_dots_but_the_source_keeps_them():
    """A model that copies a row of dots from a table of the source may never stop."""
    read = []

    def model(msgs, schema):
        read.append(msgs[-1]["content"])
        return SUPPORTED

    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="a.txt", data=LEADERS)
        whole = EP.whole_documents_for(s, ["Business returns are 28 percent of all the returns filed."], 100_000)
        assert whole
        for documents in (None, whole):
            v = EP.verify_claim(s, "Of all the returns filed, 28 percent are business returns.", llm_call=model, documents=documents)
            assert v["verdict"] == "VERIFIED" and ". . . . . . . ." in v["evidence_verbatim"]
    assert len(read) == 2 and all("Business returns ... 28 percent" in r and "____" not in r for r in read)


@pytest.mark.parametrize("text", ["a | | | | | | | | b", "1,,,,,,,,2", "wait... then 3.14.15.92.65.35.89", "0000000000", "- a\n- b\n- c\n- d\n- e\n- f\n- g"])
def test_shortening_rows_of_signs_does_not_touch_tables_numbers_or_lists(text):
    assert F._short_rows(text) == text


def test_an_answer_broken_off_is_asked_once_more():
    calls = []

    def model(msgs, schema):
        calls.append(1)
        if len(calls) == 1:
            raise motori.RispostaInterrotta("Ollama: prediction aborted, token repeat limit reached")
        return SUPPORTED

    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="a.txt", data=LEADERS)
        v = EP.verify_claim(s, "Of all the returns filed, 28 percent are business returns.", llm_call=model)
        assert v["verdict"] == "VERIFIED" and len(calls) == 2
        calls.clear()

        def always(msgs, schema):
            calls.append(1)
            raise motori.RispostaInterrotta("again")
        v = EP.verify_claim(s, "Of all the returns filed, 28 percent are business returns.", llm_call=always)
        assert v["stage"] == "prosecutor_unreadable" and len(calls) == 2


def test_an_engine_that_goes_away_leaves_what_was_checked_so_far():
    draft = "\n".join(f"Of all the returns filed, {n} percent are business returns." for n in (28, 29, 30, 31, 32, 33, 34, 35))
    seen = []

    def model(msgs, schema):
        seen.append(1)
        if len(seen) > 3:
            raise ConnectionError("connection refused by http://anna:finta-lunga-9@localhost:11434")
        return SUPPORTED

    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="a.txt", data=LEADERS)
        events = list(EP.audit_draft_stream(s, draft, llm_call=model))
        end = events[-1]
        assert end["type"] == "complete" and "connection refused" in end["summary"]["engine_error"]
        assert "finta-lunga-9" not in end["summary"]["engine_error"]
        done = [e for e in events if e["type"] == "claim_verdict"]
        assert end["summary"]["total_claims"] == len(done) < 8 and end["summary"]["claims_unchecked"] == 8 - len(done)
        events = list(EP.audit_draft_stream(s, draft, llm_call=lambda m, sc: SUPPORTED))
        assert events[-1]["summary"]["engine_error"] is None and events[-1]["summary"]["claims_unchecked"] == 0


def test_the_form_asks_for_the_evidence_before_the_verdict_even_in_alphabetical_order():
    # Some engines sort the names: a model that writes the verdict first then finds reasons for it
    for form, last in ((F.make_prosecutor_schema(["E1"]), "verdict"), (F.DEFENDER_SCHEMA, "ruling")):
        assert list(form["properties"]) == sorted(form["properties"]) == form["required"]
        assert form["required"][0].endswith("reasoning") and form["required"][-1].endswith(last)
    for locale in ("en", "it"):
        assert all(name in i18n.prompt("prosecutor_system", locale) for name in F.make_prosecutor_schema([])["required"])
        assert all(r in i18n.prompt("defender_system", locale) for r in F.DEFENDER_SCHEMA["properties"]["b_ruling"]["enum"])


def test_what_the_source_does_not_say_is_not_a_contradiction():
    def model(msgs, schema):
        if "b_ruling" in schema["properties"]:
            return json.dumps({"a_reasoning": "No deadline there.", "b_ruling": "SOURCE_IS_SILENT"})
        return json.dumps({"a_reasoning": "x", "b_evidence_id": "E1", "c_source_value": "in writing",
                           "d_claimed_value": "within 30 days", "e_verdict": "contradicted"})
    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="rules.md", data=b"# Complaints\nThe office must answer every complaint in writing.\n")
        v = EP.verify_claim(s, "The office must answer every complaint within 30 days.", llm_call=model)
    assert (v["verdict"], v["reasoning"]) == ("COVERAGE_UNKNOWN", "No deadline there.")
