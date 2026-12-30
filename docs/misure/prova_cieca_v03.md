# Blind test of the draft audit (Verice v0.3)

Run on 2026-12-30 with `qwen3.5:9b` at temperature 0. It asked whether either of two checks stops the sentences that
the model approves by mistake, without stopping too many true ones:

- **Defender rule:** when the model's first reading finds a conflict and the second withdraws it, the sentence is left
  to check instead of being marked as verified. No extra model call.
- **Second check:** one more question to the model for each approved sentence, answered with one letter. If the
  probability of the "not supported" letter is too high, the approval is withdrawn.

**Result: inconclusive for both.** The rules fixed before the test asked for at least 10 wrong approvals, and there were 9.

## Method

- 240 sentences, 40 for each of six public documents: 125 wrong, 15 about something the document does not say, 100 true.
  Each sentence was checked against its own document only.
- Another AI model chose the documents and wrote the sentences and the labels. The labels stayed closed until the
  runs were over. Three of the documents agreed beforehand were replaced before the runs.
- Code, prompts and the threshold of the second check (-1) were frozen first, on older data.
- Fixed limits: a check passes if it stops at least half of the wrong approvals and at most 7% of the true ones. With
  fewer than 10 wrong approvals or 75 true ones the result is inconclusive.

| Document | Pages |
|---|---:|
| Regulation (EU) 2023/2854, Data Act (English) | 71 |
| NIST SP 800-88r2 (English) | 48 |
| Ubiquiti UAP-AC-PRO quick start guide (English) | 28 |
| EMA product information, Jardiance (Italian) | 64 |
| BancoPosta Start account information sheet (Italian) | 16 |
| Trenitalia Intercity service charter 2026 (Italian) | 29 |

## What each check stopped

| Stopped by | Wrong approvals (of 9) | True approvals (of 82) |
|---|---:|---:|
| Defender rule | 4 | 3 (4%) |
| Second check | 8 | 9 (11%) |
| Both | 8 | 10 (12%) |

- **The Defender rule stays.** It met the other limits, but it is not confirmed. In a draft with few errors, most of the
  sentences it stops will be true: they are left to check, not marked as wrong.
- **The second check was removed.** It was over the 7% limit, and on the older data it added 2 wrong sentences
  stopped and 3 true ones to what the rule already stopped.

## The whole audit, with the Defender rule

| Sentences | Verified | Flagged as conflicts | Left to check |
|---|---:|---:|---:|
| 125 wrong | 5 | 93 | 27 |
| 15 absent from the document | 0 | 1 | 14 |
| 100 true | 79 | 2 | 19 |

For 15 of the 19 true sentences left to check, the model did not find the supporting passage.

## After the test: long documents

Five of the six documents are too long to be read whole, so the model received only the six best passages. Two causes
of the missed passages were found and fixed:

- the search used only the first 14 words of a sentence, and now uses all of them (up to 40);
- a PDF passage is often half a sentence, and now comes with the text just before and after it.

Without a model, the evidence given to it contains most of the source text for 168 of the 187 sentences that have one
in these five documents; before, for 137. The same sentences were then checked again with `qwen3.5:9b`, with a rule fixed before the run:

| 240 sentences | Before | After |
|---|---:|---:|
| True, verified (of 100) | 79 | 87 |
| True, flagged as conflicts | 2 | 2 |
| Wrong, flagged as conflicts (of 125) | 93 | 109 |
| Wrong, verified | 5 | 3 |
| Absent, verified (of 15) | 0 | 0 |

This is **not** a blind result: the causes were found on these same sentences. It shows that nothing got worse here,
not how large the gain is on other documents. Some answers did change for the worse: 5 true sentences went from
verified to left to check, and 2 wrong ones from left to check to verified. The 40 sentences on the guide, which is
read whole, were not run again because this change does not affect them.

## Second blind test: long documents

Run on 2026-12-30 on documents never used before, to see whether the gain above holds. **Result: confirmed**, by a rule
fixed before the documents were downloaded and the sentences written.

- Compared: the code before the change (`32ce376`) and after it (`c9e2312`), with `qwen3.5:9b` at temperature 0.
- 360 sentences, 36 for each of ten public documents (40 to 225 pages, five in English and five in Italian), all too long
  to be read whole.
- The pages were drawn at random. One Gemini model wrote the sentences without knowing what had changed; the quote behind
  each true or wrong one had to be in the document word for word; a second Gemini model labelled each one again, and
  those on which the two disagreed were dropped. The labels stayed closed until both runs were over.

| 360 sentences | Before | After |
|---|---:|---:|
| True, verified (of 200) | 143 | 182 |
| True, flagged as conflicts | 1 | 1 |
| Wrong, flagged as conflicts (of 140) | 98 | 116 |
| Wrong, verified | 7 | 8 |
| Absent, verified (of 20) | 0 | 0 |

44 true sentences were gained and 5 lost (exact one-sided p < 0.001). More true sentences were verified in nine documents
out of ten; in the tenth, Berkshire Hathaway's annual report, they went from 18 to 17.

**What did not improve:** wrong sentences verified. Five are new and four are gone. Most of the eight differ from the
source in one detail (a ministry, the year of a decree, the number of an article) that the model does not notice even with
the right passage in front of it. Four of them are in the insurance document, where there was one before.

## Limits

- The three planned runs gave identical answers, so they count as one.
- The 19 sentences that decide the table of the two checks were compared with the documents by an AI assistant, which
  found no clearly wrong label. The other labels were not checked, and no person labelled a sample.
- One model on one computer. More than half of the sentences of the first test, and 39% of the second, were wrong on
  purpose: real drafts contain fewer errors, so these shares do not carry over to them.
- In the second test both labels come from Gemini models, which can share the same mistake. The Chat was not measured.
- These sentences have now been seen: a later change measured on them is no longer a blind test.
