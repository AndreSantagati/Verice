"""Second check of the sentences the model approved: one more question, answered with a single letter.

It can only withdraw an approval, never give one. The answer is read from the probabilities of the letters A and B,
not from the letter alone, so it needs an engine that returns them and a threshold measured for that exact model.
`CALIBRATED` is empty until the blind test is passed: until then no audit uses this check."""
from __future__ import annotations

import hashlib
import math
from collections.abc import Callable
from dataclasses import dataclass

from .store import EpistemicStore

# Approvals given by the model. Those of the code and of the analyst are never checked again.
MODEL_APPROVAL_STAGES = ("prosecutor_supported", "defender_falsified_alarm")

# The model reads the whole document up to this size; beyond it, the cited passage and the text around it.
WHOLE_DOCUMENT_CHARS = 36_000
AROUND_CHARS = 3_000
TOP_TOKENS = 20
MIN_PROBABILITY = 1e-9

SYSTEM_PROMPT = (
    "Confronta BOZZA e FONTE. Rispondi SOLO con una lettera:\n"
    "A = la bozza corrisponde esattamente alla fonte (stesso significato, valori, unità, soggetto, obbligo, eccezioni).\n"
    "B = la bozza modifica, contraddice o non è coperta dalla fonte."
)
USER_PROMPT = "FONTE:\n{source}\n\nBOZZA:\n{claim}\n\nRisposta (A o B):"

# (model digest, setup_id()) -> threshold. A new version of the model or of the question needs a new measurement.
CALIBRATED: dict[tuple[str, str], float] = {}


def setup_id() -> str:
    """Identifies everything the threshold was measured with, besides the model."""
    parts = (SYSTEM_PROMPT, USER_PROMPT, WHOLE_DOCUMENT_CHARS, AROUND_CHARS, TOP_TOKENS)
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()[:16]


def calibrated_threshold(model_digest: str) -> float | None:
    return CALIBRATED.get((model_digest, setup_id())) if model_digest else None


def chars_for_window(num_ctx: int) -> int:
    """What surely fits in the model's window, with room for the question (2.8 characters per token at worst)."""
    return int((num_ctx - 1024) * 2.8)


def messages(claim: str, source: str) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": USER_PROMPT.format(source=source, claim=claim)},
    ]


def margin(top_tokens: list[dict]) -> float | None:
    """How much more likely B (differs) is than A (matches), as a log ratio. None: neither letter was returned."""
    p = {"A": 0.0, "B": 0.0}
    for t in top_tokens:
        letter = str(t.get("token") or "").strip().upper()
        if letter in p:
            p[letter] += math.exp(min(0.0, float(t["logprob"])))
    if not any(p.values()):
        return None
    return math.log(max(p["B"], MIN_PROBABILITY)) - math.log(max(p["A"], MIN_PROBABILITY))


def source_text(store: EpistemicStore, span_id: str, *, max_chars: int = WHOLE_DOCUMENT_CHARS) -> str:
    """The document of the cited span if it is short enough, otherwise the span and the text around it."""
    with store._lock:
        rows = store.db.execute(
            "SELECT span_id, verbatim_masked FROM spans WHERE doc_id = (SELECT doc_id FROM spans WHERE span_id = ?) "
            "ORDER BY COALESCE(page_num, 0), rowid",
            (span_id,),
        ).fetchall()
    texts = [r["verbatim_masked"] for r in rows]
    if sum(len(t) + 1 for t in texts) <= min(max_chars, WHOLE_DOCUMENT_CHARS):
        return "\n".join(texts)
    at = next(i for i, r in enumerate(rows) if r["span_id"] == span_id)
    before = "\n".join(texts[max(0, at - AROUND_CHARS):at])[-AROUND_CHARS:]
    after = "\n".join(texts[at + 1:at + 1 + AROUND_CHARS])[:AROUND_CHARS]
    return "\n".join(t for t in (before, texts[at], after) if t)


@dataclass
class SecondCheck:
    """`ask` sends the messages and returns the likeliest first tokens, or None if the engine does not give them."""

    ask: Callable[[list[dict]], list[dict] | None]
    threshold: float
    max_chars: int = WHOLE_DOCUMENT_CHARS
    available: bool = True

    def withdraws(self, store: EpistemicStore, claim: str, span_id: str) -> bool:
        if not self.available:
            return False
        top = self.ask(messages(claim, source_text(store, span_id, max_chars=self.max_chars)))
        if top is None:
            self.available = False
            return False
        m = margin(top)
        return m is None or m > self.threshold
