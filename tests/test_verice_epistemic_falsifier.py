"""Tests for Verice v0.3 3-Stage Falsification Engine (Human Ledger -> Invariant Judge -> Prosecutor/Defender)."""
import json

from verice import epistemic as EP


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
        if "verdict" in schema.get("properties", {}):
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
            if "verdict" in schema["properties"]:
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
        if "ruling" in schema["properties"]:
            return json.dumps({"reasoning": "another year", "ruling": "TRUE_CONTRADICTION"})
        return json.dumps({"reasoning": "ok", "evidence_id": "E1", "source_value": "", "claimed_value": "", "verdict": "supported"})

    with EP.EpistemicStore(":memory:") as s:
        EP.compile_tier0(s, filename="a.txt", data=source)
        verdict = lambda act: EP.verify_claim(
            s, f"The safety papers required by {act} are kept on the building site.", llm_call=model)["verdict"]
        assert verdict("legislative decree no. 81/2006") == "CONFIRMED_CONFLICT"
        assert verdict("legislative decree no. 81/2008") == "VERIFIED"
        assert verdict("the law") == "VERIFIED"
