"""What the model reads when a document is too long to be given whole: the search words and the text around a passage."""
import json

from verice import epistemic as EP
from verice.epistemic import falsifier as FA


def _store(blocks, *, doc_type="pdf"):
    """`blocks`: (text, section) of one document, in reading order."""
    store = EP.EpistemicStore(":memory:")
    store.upsert_document(doc_id="D1", filename=f"rules.{doc_type}", sha256="0" * 64, doc_type=doc_type)
    ids = [store.insert_span(doc_id="D1", verbatim=text, span_kind="prose", section_path=section, page_num=1)
           for text, section in blocks]
    return store, ids


def _around(store, wanted, *, budget=8_000, skip=()):
    spans = [sp for sp in EP.lookup_entity(store, wanted, top_k=1)["spans"]]
    return [sp["span_id"] for sp in EP.with_text_around(store, spans, budget_chars=budget, skip=set(skip))]


HALVES = [("Opening remarks on stations.", "A"), ("If no reply arrives within 120 days, the passenger", "A"),
          ("is owed twenty percent of the fare.", "A"), ("Closing remarks on luggage.", "A")]


def test_the_words_at_the_end_of_a_long_sentence_are_searched():
    noise = [(f"Clause {i}: alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november", "A")
             for i in range(8)]
    store, ids = _store([*noise, ("Zebra crossings are repainted yearly.", "A")])
    sentence = "Alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november zebra crossings repainted"
    with store:
        assert ids[-1] in [sp["span_id"] for sp in EP.lookup_entity(store, sentence, top_k=6)["spans"]]


def test_a_passage_comes_with_the_text_before_and_after_it_in_reading_order():
    store, ids = _store(HALVES)
    with store:
        assert _around(store, "reply within 120 days") == ids[:3]


def test_the_text_around_never_brings_back_a_dismissed_source_nor_passes_the_limit():
    store, ids = _store(HALVES)
    with store:
        assert _around(store, "reply within 120 days", skip=[ids[2]]) == ids[:2]
        assert _around(store, "reply within 120 days", budget=len(HALVES[1][0])) == [ids[1]]


def test_outside_pdfs_another_section_is_not_added():
    blocks = [("Backups are kept 30 days.", "AC-1"), ("Reply arrives within 120 days.", "AC-2"), ("Access is logged.", "AC-2")]
    store, ids = _store(blocks, doc_type="docx")
    with store:
        assert _around(store, "reply within 120 days") == ids[1:]


def test_table_rows_are_neither_widened_nor_added():
    with EP.EpistemicStore(":memory:") as store:
        EP.compile_tier0(store, filename="fees.csv", data=b"Fee,Amount\nTransfer,1\nWithdrawal,2\nCheque,3\n")
        assert _around(store, "withdrawal amount") == ["T1:r2"]


def test_the_model_reads_the_rest_of_the_sentence_and_can_cite_it():
    store, ids = _store(HALVES)
    asked = []

    def model(msgs, schema):
        asked.append(msgs[-1]["content"])
        cited = next(line.split("]")[0][1:] for line in asked[0].splitlines() if f"span {ids[2]} " in line)
        return json.dumps({"reasoning": "ok", "evidence_id": cited, "source_value": "", "claimed_value": "", "verdict": "supported"})

    with store:
        res = EP.verify_claim(store, "No answer within 120 days: travellers receive back a fifth.", llm_call=model)
    assert "is owed twenty percent" in asked[0]
    assert (res["verdict"], res["evidence_span_id"]) == (EP.VERDICT_VERIFIED, ids[2])


def test_a_source_dismissed_by_the_analyst_is_not_read_again_as_text_around():
    store, ids = _store(HALVES)
    claim = "If no reply arrives within 120 days, the passenger gets nothing."
    asked = []

    def model(msgs, schema):
        asked.append(msgs[-1]["content"])
        return json.dumps({"reasoning": "", "evidence_id": None, "source_value": "", "claimed_value": "", "verdict": "not_found"})

    with store:
        sha = store.db.execute("SELECT sha256_masked FROM spans WHERE span_id = ?", (ids[2],)).fetchone()[0]
        store.record_human_judgment(fingerprint=FA.compute_ledger_fingerprint(claim, sha), action="dismiss_false_positive",
                                    note="", claim_preview=claim, span_id=ids[2])
        EP.verify_claim(store, claim, llm_call=model)
    assert asked and all("twenty percent" not in text for text in asked)
