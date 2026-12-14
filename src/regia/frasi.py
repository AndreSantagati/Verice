"""
Regia — indice delle frasi della groundtruth.

Il modello non copia mai una citazione: indica il numero di una frase (S42) e
il codice inserisce il testo esatto. Perché funzioni, ogni frase deve essere
una sottostringa letterale del file, così che chiunque possa ritrovarla.

Che cosa si scarta: front matter, blocchi di codice, immagini, commenti HTML,
righe di tabella e frasi con il carattere | (spezzerebbe una tabella Markdown
quando la frase viene citata dentro una cella), frasi troppo corte per dire
qualcosa o troppo lunghe per essere una frase.
"""
import re
from dataclasses import dataclass

MIN_CARATTERI = 30
MAX_CARATTERI = 400
# Fine di frase: punto, punto esclamativo o interrogativo seguiti da spazio e
# maiuscola, oppure due punti a fine riga. Non spezza «e.g. », «i.e. », «v1.17».
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_FINE = re.compile(r"(?<=[.!?])\s+(?=[A-Z_*`\[(])")


@dataclass(frozen=True)
class Frase:
    id: str
    file: str
    testo: str


def _blocchi(testo):
    """Paragrafi utili del Markdown, nell'ordine, senza codice né front matter."""
    righe, dentro_codice, inizio = testo.splitlines(), False, 0
    if righe and righe[0].strip() == "---":
        for i in range(1, len(righe)):
            if righe[i].strip() == "---":
                inizio = i + 1
                break
    corrente = []
    for r in righe[inizio:]:
        s = r.strip()
        if s.startswith("```") or s.startswith("~~~"):
            dentro_codice = not dentro_codice
            if corrente:
                yield corrente
                corrente = []
            continue
        if dentro_codice:
            continue
        if not s or s.startswith(("|", "<!--", "![", "<", ":::")) or re.fullmatch(r"[-*_=]{3,}", s):
            if corrente:
                yield corrente
                corrente = []
            continue
        if s.startswith("#"):  # i titoli sono frasi a sé
            if corrente:
                yield corrente
                corrente = []
            yield [s.lstrip("#").strip()]
            continue
        corrente.append(s)
    if corrente:
        yield corrente


def indicizza(groundtruth):
    """`groundtruth`: {percorso: testo}. Restituisce la lista di Frase,
    numerate S1, S2... nell'ordine dei file e del testo."""
    frasi = []
    for file, testo in groundtruth.items():
        for blocco in _blocchi(testo):
            # Una riga di elenco è un'unità; le righe di un paragrafo si
            # uniscono solo se nel file sono davvero contigue con uno spazio.
            unita = []
            for riga in blocco:
                unita.append(re.sub(r"^([-*+]|\d+\.)\s+", "", riga))
            for u in unita:
                for f in _FINE.split(u):
                    f = f.strip()
                    if not (MIN_CARATTERI <= len(f) <= MAX_CARATTERI) or "|" in f:
                        continue
                    # 1.1: anche senza la sintassi dei link deve restare una frase
                    # (un elenco di soli link diventava una citazione «troppo corta»).
                    if len(re.sub(r"[*_`#>]", "", _LINK.sub(r"\1", f)).strip()) < MIN_CARATTERI:
                        continue
                    if f not in testo:  # deve restare una sottostringa letterale
                        continue
                    frasi.append(Frase(f"S{len(frasi) + 1}", file, f))
    return frasi
