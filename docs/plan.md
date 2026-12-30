# Verice: plan by field (approved on 2026-12-30)

**Goal.** On the user's own computer, come as close as the model allows to what the best frontier model does on the same task
(at least 75% with a 4B), in a time proportioned to the task, and say so openly where that is not possible.

## Rules for every field

1. **Yardstick.** Local and frontier models get the same new tasks, the same material and the same checks. The reference is the
   best frontier result in that field, not always the same model. Published benchmarks only help choose what to try: they
   use other tools, settings and task sizes.
2. **Bar.** Share of the reference to reach, for each pair of field and model: 75% up to 4B, 80% for about 9B (target 85%), 90%
   from 26B up. Below it, Verice does not offer that model for that field, or marks it experimental.
3. **Confident errors.** Wrong answers presented as certain: at most 2 points more than the reference. A lower quality is
   acceptable only if the rest is declared as "not sure".
4. **Time.** Never above 5 minutes for a small task (one page, two files), 15 for a medium one, 60 in the background, with
   progress shown, for a large one, reading the files included. The ratio to the frontier model is shown but does not decide
   (until 2026-12-30 it had to be at most 3; changed after the first result, because a wait of a minute is acceptable).
5. **Local.** No cloud model, ever. Frontier models are used only by the developers' test bench, on public or invented
   material. Web search is a separate switch, off by default: it shows the words before sending them, treats pages as
   untrusted text and is not available in Projects marked confidential.
6. **Running code.** Only in Docker, without network. Without Docker, Verice proposes and never says "fixed". The container
   protects the computer; only tests show that the code is right.
7. **When a field fails**, the frontier model is put inside Verice in place of the local one, on the same tasks:
   - it succeeds: the limit is the local model. Use a larger one, or split the task into smaller steps;
   - it fails too: the limit is Verice. Fix it;
   - at most two rounds of fixes, each measured on new tasks. Then the field stays experimental until something new appears.

## What to expect from the hardware (to be measured, not promised)

| Computer | Likely model | Realistic fields |
|---|---|---|
| 16 GB of RAM, no graphics card | 2-4B | Chat, short documents, reports of scanners |
| 32 GB of RAM or 6-8 GB card | 4-9B | The above, long documents, small scripts |
| 12-16 GB card or 24 GB Mac | 9-35B | All, including fixes on a few files |
| 24 GB card or more | 27-35B | All, including larger projects |

Verice already chooses the model from memory and speed. Missing: the measured quality for each field, and hiding, not only
penalising, what is too slow to use (today below 8 tokens per second).

## Fields, in order

| | Field | Who does what | Done when |
|---|---|---|---|
| 0 | Common base | One engine; packs chosen at installation, with only what they need; one test bench for local and frontier models | Documents and Chat are measured against a frontier model |
| 1 | Vulnerability assessment | Scanners and rules find; the model explains, sorts and discards false alarms; the audit checks every statement; report plus questions about it | Bar met on real projects with known flaws |
| 2 | Testing local AI models | Fixed attacks and variations; code judges where it can, a second model where it cannot | The judge's error rate is known and low |
| 3 | Reviewing and fixing code | The model proposes; tests decide: one that fails before the fix and passes after, and none broken. First Python and JavaScript/TypeScript, then Java, C# and Go | Bar met on small and medium projects |
| 4 | Pentest support | Plan and scan of authorised targets only, confirmed before each scan; explains how a flaw could be exploited, how to check it safely and how to fix it. Verice never exploits | Bar met on a lab with known flaws |
| 5 | Code from scratch | Specification, tests, then code in small steps | Bar met on small, then medium programs |

## Known so far

- Checking documents: 182 of 200 true sentences verified, 8 of 140 wrong ones approved (`qwen3.5:9b`, blind).
- Linking requirements between documents: 64% of Gemini. Code from scratch on multi-file tasks: 5 and 3 tests of 99 against
  99 for Gemini (`gemma4:e4b`, 7 December). Both below the bar.
- Checking documents against Opus 5.6, 360 sentences on 10 public documents already used in earlier tests: Opus 100% right.
  `qwen3.5:9b` in Verice 88% right and 2.5% wrong but certain, one sentence at a time (125 seconds per document); 88% and
  2.8%, four at a time (64 seconds). The same model alone: 52% and 8%. Quality and time meet the bar, confident errors are
  just above it. Checking four together does not cause them: 8 of the 9 and 10 errors are the same sentences.
- Tried on the same sentences and dropped: one-sentence reasoning (errors from 4 to 10 on 4 documents), approval at a glance
  when the model is sure (6 wrong approvals in 51 at 90%), no presence penalty, word guessing in llama.cpp (at most 8% faster).
- Scanner: 20 of 20 problems on 8 invented cases. On 44 real Python packages it raised 690 alarms, 454 of them from one
  mistake (a module named `requirements.py` read as a list of dependencies); after the fixes, 223. How many of the
  remaining ones matter, and how many real flaws it misses, is not measured.
