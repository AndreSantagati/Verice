"""
Regia 2.0 — le pagine intere, con le frasi citabili numerate dentro.

Il ciclo 002 ha misurato che mostrare al modello 30 frasi isolate invece delle
pagine gli fa negare protezioni documentate altrove (errore C2), anche quando
il modello è Opus (dall'83% al 59% di affermazioni sostenute). Qui il modello
legge le pagine come sono, e ogni frase citabile porta davanti il suo numero:
«[S12] The EKF checks...». La citazione resta per numero: il codice inserisce
il testo esatto, come nella 1.x.

Si tolgono solo le parti che costano token senza dire niente al lettore:
front matter, blocchi di codice, immagini, commenti e tag HTML, indirizzi dei
link (il testo del link resta). Le tabelle restano: si leggono ma non si
citano, perché frasi.py le scarta (il carattere | spezzerebbe la tabella del
rapporto).
"""
import re

CODICE = re.compile(r"^[ \t]*(```|~~~)[^\n]*\n.*?^[ \t]*\1[^\n]*$", re.M | re.S)
FRONT_MATTER = re.compile(r"\A---\n.*?\n---[ \t]*\n", re.S)
IMMAGINE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
COMMENTO = re.compile(r"<!--.*?-->", re.S)
TAG = re.compile(r"</?[A-Za-z][^>\n]*>")
MARCATORE = re.compile(r"\[(S\d+)\] ")


def _segna(testo, frasi_file):
    """Inserisce «[S12] » davanti a ogni frase, cercandola nell'ordine del file
    e fuori dai blocchi di codice."""
    codice = [m.span() for m in CODICE.finditer(testo)]
    pezzi, cursore = [], 0
    for f in frasi_file:
        pos = testo.find(f.testo, cursore)
        while pos >= 0 and any(a <= pos < b for a, b in codice):
            pos = testo.find(f.testo, pos + 1)
        if pos < 0:
            continue
        pezzi += [testo[cursore:pos], f"[{f.id}] "]
        cursore = pos
    return "".join(pezzi + [testo[cursore:]])


def _pulisci(testo):
    t = FRONT_MATTER.sub("", testo)
    t = CODICE.sub("", t)
    t = COMMENTO.sub("", t)
    t = IMMAGINE.sub("", t)
    t = LINK.sub(lambda m: m.group(1), t)
    t = TAG.sub("", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def rendi(groundtruth, frasi):
    """{file: (testo da mostrare, {id delle frasi visibili})}. Una frase che
    il montaggio non riesce a collocare resta citabile dalla ricerca ma non
    compare nelle pagine: l'insieme dei visibili lo dice."""
    per_file = {}
    for f in frasi:
        per_file.setdefault(f.file, []).append(f)
    out = {}
    for file, testo in groundtruth.items():
        t = _pulisci(_segna(testo, per_file.get(file, [])))
        out[file] = (t, set(MARCATORE.findall(t)))
    return out
