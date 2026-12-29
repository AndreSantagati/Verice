"""Lingua di un messaggio breve, dalle parole più comuni. Nessuna dipendenza e nessuna chiamata al modello.

Serve alla Chat: le istruzioni di Verice sono in italiano e un modello piccolo tende a rispondere in quella
lingua anche a chi scrive in inglese. Nel dubbio la risposta è None: meglio nessuna indicazione che una sbagliata.
"""
from __future__ import annotations

import re

# Una parola che esiste in più lingue («su», «no», «a», «i») sta in tutte: da sola deve dare parità, cioè None.
_PAROLE = {
    "it": "il lo la gli le un una di del dello della dei degli delle da dal dalla nel nella sul sulla che chi cui non "
          "è sono sei siamo ho hai abbiamo per con come cosa cos quale quali quanto quanta quanti quante quando dove "
          "perché questo questa questi queste puoi può posso possiamo possono mi ci si se più anche fammi dimmi "
          "spiegami i in a al ai alla allo alle su no sì me o e ed ma",
    "en": "the a an of to in on for with from by at and or is are was were be do does did can could should would will "
          "have has had what which who whom how when where why this that these those my your our their it its we you i "
          "not if there please no me on so but",
    "fr": "le la les un une des du de et est sont dans pour avec sur que qui quoi quel quelle quels quelles comment "
          "quand où pourquoi ce cette ces nous vous je tu il elle ne pas au aux on se si a à y en me son sa ses ou mais non",
    "es": "el la los las un una unos unas de del y es son en para con por que qué quién cuál cuáles cómo cuándo dónde "
          "cuánto cuánta cuántos este esta estos estas yo nosotros no se su sus al si sí a o e me mi pero",
    "de": "der die das den dem ein eine einen einem und ist sind im in zu für mit auf von was wer wie wann wo warum "
          "welche welcher welches dieser diese dieses ich wir sie nicht wenn du es an am so los man oder aber",
}
_PAROLE = {k: frozenset(v.split()) for k, v in _PAROLE.items()}
NOMI = {"it": "Italian", "en": "English", "fr": "French", "es": "Spanish", "de": "German"}
_LUNGO = 600        # oltre, un messaggio su più righe contiene spesso un testo incollato in un'altra lingua


def _conta(testo: str) -> str | None:
    parole = re.findall(r"[^\W\d_]+", testo.lower())
    punti = sorted(((sum(p in voc for p in parole), k) for k, voc in _PAROLE.items()), reverse=True)
    return punti[0][1] if punti[0][0] > punti[1][0] else None


def lingua_messaggio(testo: str) -> str | None:
    """Codice della lingua («it», «en», «fr», «es», «de») o None se non è chiara."""
    testo = (testo or "").strip()
    righe = [r for r in testo.splitlines() if r.strip()]
    if len(testo) > _LUNGO and len(righe) > 1:
        prima, ultima = _conta(righe[0]), _conta(righe[-1])
        return prima if prima == ultima else None
    return _conta(testo)


def lingua_documento(testo: str) -> str | None:
    """Codice della lingua di un documento, dalle sue prime pagine, o None se non è chiara."""
    return _conta((testo or "")[:6000])


def altra_lingua(domanda: str, documento: str) -> bool:
    """True se la domanda e il documento sono in lingue diverse: le parole in comune allora non dicono se il
    documento è quello giusto."""
    d, t = lingua_messaggio(domanda), lingua_documento(documento)
    return bool(d and t and d != t)


def istruzione_lingua(testo: str, precedenti: list[str] | None = None, *, con_documenti: bool = False) -> str:
    """Riga da mettere in fondo alle istruzioni, o "" se la lingua non è chiara. In italiano, la lingua delle
    istruzioni, serve solo `con_documenti`: quelli in un'altra lingua possono trascinare la risposta.
    `precedenti`: i messaggi passati dell'utente, dal più vecchio; contano se l'ultimo è troppo breve («ok»)."""
    codice = lingua_messaggio(testo)
    if codice is None and len(testo or "") <= _LUNGO:
        codice = next((c for c in map(lingua_messaggio, reversed(precedenti or [])) if c), None)
    if codice is None or (codice == "it" and not con_documenti):
        return ""
    return (f"\n\n## Language\nThe user writes in {NOMI[codice]}: write the whole answer in {NOMI[codice]}, whatever "
            "the language of these instructions or of the documents, unless the user asks for another language.")
