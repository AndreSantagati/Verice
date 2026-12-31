"""What the model reads when a document is too long to be given whole: the search words and the text around a passage."""
import json

import pytest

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


def _top(blocks, sentence, *, top_k=6):
    store, ids = _store(blocks)
    with store:
        found = [sp["span_id"] for sp in EP.lookup_entity(store, sentence, top_k=top_k)["spans"]]
    return [ids.index(i) for i in found]


def test_a_number_with_a_separator_is_searched_whole():
    # Split at the comma, «16,400» is «16» and «400»: every row of the table looks as good as the right one
    rows = [(f"{n},400\n{n},450\n16\n7\n400\n450", "Rates") for n in range(20, 44)]
    right = ("16,400\n16,450\n596\n3,995\n6,570\n7,391\n16,450\n16,500\n592\n3,995\n6,590\n7,414", "Rates")
    assert 24 in _top([*rows, right], "A figure from $16,400 up to $16,450 is in the first row.", top_k=3)


def test_the_title_repeated_in_every_sentence_does_not_hide_the_rare_words():
    title = [(f"Model Law on Public Procurement, procuring entity, clause {i}", "Law") for i in range(15)]
    other = [(f"Suppliers present submission {i} in a sealed envelope", "Law") for i in range(60)]
    right = ("Errors of arithmetic discovered in this way are corrected, and prompt notice of it is given to whoever wrote them.", "16")
    assert 75 in _top([*title, *other, right], "Under the Model Law on Public Procurement, the procuring entity gives notice of any arithmetic slip.")


def test_another_form_of_the_word_is_found_in_both_languages():
    noise = [(f"Clause {i}: the entity keeps the record of a method", "A") for i in range(12)]
    assert 12 in _top([*noise, ("Whoever terminates it early owes the balance.", "A")], "The entity keeps the record of a terminated method.")
    noise = [(f"Comma {i}: il Comune chiede alla ditta le rate del contratto", "A") for i in range(12)]
    assert 12 in _top([*noise, ("La reintegrazione avviene ove sia venuta meno.", "A")],
                      "Il Comune chiede alla ditta di reintegrare le rate del contratto.")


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


def test_the_second_reading_sees_the_other_passages_too():
    store, _ = _store([("Article 52. Single-source procurement, in the cases of article 29.", "Article 52"), ("Filler on fees.", "B"),
                       ("Filler on dates.", "B"), ("A catastrophic event makes other methods impractical.", "Article 29")])
    seen = []

    def model(msgs, schema):
        if "b_ruling" in schema["properties"]:
            seen.append(msgs[-1]["content"])
            return json.dumps({"a_reasoning": "ok", "b_ruling": "COMPATIBLE_OR_OMISSION"})
        text = msgs[-1]["content"]
        cited = next(e for e in schema["properties"]["b_evidence_id"]["enum"]
                     if e and "catastrophic" in text.split(f"[{e}]")[1].split("[E")[0])
        return json.dumps({"a_reasoning": "x", "b_evidence_id": cited, "c_source_value": "29", "d_claimed_value": "52", "e_verdict": "contradicted"})
    with store:
        EP.verify_claim(store, "Article 52 allows single-source procurement when a catastrophic event makes other methods impractical.", llm_call=model)
    assert "THE OTHER PASSAGES" in seen[0] and "in the cases of article 29" in seen[0]
    assert seen[0].count("A catastrophic event makes other methods impractical.") == 1


@pytest.mark.parametrize("name", ["rules.md", "rules.txt"])
def test_a_numbered_paragraph_keeps_the_article_it_belongs_to(name):
    mark = "## " if name.endswith(".md") else ""
    text = (f"{mark}Article 7. Permissions\n\n1. The clerk may open the archive only on Mondays.\n\n"
            "2. The clerk shall keep the log for 30 days.\n\n3. Storage of records\n\nThe log is kept in the archive room.\n")
    with EP.EpistemicStore(":memory:") as store:
        EP.compile_tier0(store, filename=name, data=text.encode("utf-8"))
        sections = {r["verbatim"].split(".")[0]: r["section_path"] for r in store.db.execute("SELECT verbatim_masked AS verbatim, section_path FROM spans")}
    assert "Article 7" in sections["1"] and "Article 7" in sections["2"]
    assert sections["The log is kept in the archive room"].endswith("3. Storage of records")


def test_the_names_of_the_columns_can_take_several_rows() -> None:
    from verice.epistemic.compiler import _split_table

    # A caption over the whole width, groups of columns, then the years: a cell covered by a merged one is None.
    caption, names, rows = _split_table([
        ["Growth and prices", None, None, None, None],
        ["COUNTRY", "Output", None, "Prices", None],
        [None, "2021", "2022", "2021", "2022"],
        ["World", "6.5", "3.5", "4.7", "8.7"],
        ["Japan", "2.6", "1.0", "-0.2", "2.5"],
    ])
    assert caption == "Growth and prices"
    assert names == ["COUNTRY", "Output · 2021", "Output · 2022", "Prices · 2021", "Prices · 2022"]
    assert rows[0] == ["World", "6.5", "3.5", "4.7", "8.7"] and len(rows) == 2

    # The amount laid out over thin columns, and two rows with no line between them.
    _, names, rows = _split_table([
        ["", "2023", None, "", "2022", None],
        ["", "Amount", None, "", "Amount", None],
        ["Premiums", "$", "5,093", "", "$", "4,100"],
        ["Losses", "", "812", "", "", "790"],
    ])
    assert names == ["", "2023 · Amount", "2022 · Amount"] and rows[0] == ["Premiums", "$ 5,093", "$ 4,100"]
    _, names, rows = _split_table([["From", "Due"], ["10", "1"], ["20\n30", "2\n3"]])
    assert names == ["From", "Due"] and rows == [["10", "1"], ["20", "2"], ["30", "3"]]


def test_the_first_row_of_a_table_of_words_is_not_taken_for_a_name() -> None:
    from verice.epistemic.compiler import _split_table

    raw = [["Role", "Duty"], ["Client", "Appoints the designer"], ["", "Checks the plan"], ["Worker", "Reports\ndefects"]]
    _, names, rows = _split_table(raw)
    assert names == ["Role", "Duty"] and rows[0] == ["Client", "Appoints the designer"]
    assert rows[1:] == [["", "Checks the plan"], ["Worker", "Reports defects"]]
    _, names, rows = _split_table([["Control", "Hours"], ["Backup", "24"], ["Total", "24"]])
    assert names == ["Control", "Hours"] and rows == [["Backup", "24"], ["Total", "24"]]
    # A table that goes on from the page before: the end of a sentence stays a row, it does not enter the name.
    end = "in line with the plan approved by the council, measured from the edge of the road to the wall that faces it"
    _, names, rows = _split_table([["TERM", "MEANING"], [None, end], ["Distance", "The shortest segment"]])
    assert names == ["TERM", "MEANING"] and rows == [["", end], ["Distance", "The shortest segment"]]
