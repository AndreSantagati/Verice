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
