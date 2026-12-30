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

## Limits

- The three planned runs gave identical answers, so they count as one.
- The 19 sentences that decide the table of the two checks were compared with the documents by an AI assistant, which
  found no clearly wrong label. The other labels were not checked, and no person labelled a sample.
- One model on one computer. More than half of the sentences were wrong on purpose: real drafts contain fewer
  errors, so these shares do not carry over to them.
- These sentences have now been seen: a later change measured on them is no longer a blind test.
