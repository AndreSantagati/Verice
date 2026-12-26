"""
Quanto pesano davvero gli esperti di un MoE: si legge dall'intestazione del file GGUF.

Perché: per sapere se un MoE può girare con gli esperti in RAM serve la ripartizione dei pesi, e la
proporzione dei parametri non basta. In gpt-oss gli esperti sono il 91% dei parametri ma il 74% dei
byte (sono quantizzati più degli altri tensori): dai soli parametri il resto del modello peserebbe
1,1 GiB, e invece sono 3,4 (letto dal file, 18/12/2026).

Solo l'intestazione, mai i pesi, e solo libreria standard. I byte di un tensore sono la distanza dal
tensore successivo: così non serve una tabella dei tipi di quantizzazione, che invecchierebbe.
Il file viene da fuori: ogni conteggio ha un tetto e qualunque anomalia vale «non si sa» (None).
"""
import re
import struct
from pathlib import Path

MAX_CHIAVI = 10_000
MAX_TENSORI = 200_000
MAX_ELEMENTI = 5_000_000            # elementi di un array: i vocabolari stanno sotto il milione
MAX_STRINGA = 16 * 1024 * 1024      # i template di chat sono testi lunghi, non enormi
MAX_INTESTAZIONE = 512 * 1024 * 1024
ALLINEAMENTO = 32                   # default del formato, se manca general.alignment

_SCALARI = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}
_STRINGA, _ARRAY = 8, 9
_ESPERTI = re.compile(r"\.ffn_\w*_(?:ch)?exps\.")
# Tabelle di lookup condizionali (es. Engram/N-gram di modelli 2026 come Qwen4-35B-A3B):
# risiedono in RAM di sistema come gli embedding per strato, non nei pesi fissi VRAM.
_TABELLE_CONDIZIONALI = re.compile(r"(?:^|\.)(?:engram|ngram|hash_embd)\b", re.I)


class _Illeggibile(ValueError):
    """Intestazione troncata, fuori dai tetti o non GGUF."""


def _leggi(f, n: int) -> bytes:
    dati = f.read(n)
    if len(dati) != n:
        raise _Illeggibile("file troncato")
    return dati


def _scalare(f, formato: str):
    return struct.unpack(formato, _leggi(f, struct.calcsize(formato)))[0]


def _stringa(f) -> bytes:
    n = _scalare(f, "<Q")
    if n > MAX_STRINGA:
        raise _Illeggibile("stringa troppo lunga")
    return _leggi(f, n)


def _valore(f, tipo: int):
    """Il valore di una chiave. Gli array si scorrono senza tenerli: sono i vocabolari."""
    if tipo in _SCALARI:
        return _scalare(f, _SCALARI[tipo])
    if tipo == _STRINGA:
        return _stringa(f)
    if tipo != _ARRAY:
        raise _Illeggibile(f"tipo sconosciuto: {tipo}")
    elemento, n = _scalare(f, "<I"), _scalare(f, "<Q")
    if n > MAX_ELEMENTI:
        raise _Illeggibile("array troppo lungo")
    if elemento in _SCALARI:
        _salta(f, n * struct.calcsize(_SCALARI[elemento]))
    elif elemento == _STRINGA:
        for _ in range(n):
            _stringa(f)
            if f.tell() > MAX_INTESTAZIONE:
                raise _Illeggibile("intestazione troppo grande")
    else:                            # array di array: nessun GGUF noto ne ha
        raise _Illeggibile("array annidato")
    return None


def _salta(f, n: int) -> None:
    if f.tell() + n > MAX_INTESTAZIONE:
        raise _Illeggibile("intestazione troppo grande")
    f.seek(n, 1)


def _tensori(f, dimensione_file: int) -> dict[str, int]:
    """{nome del tensore: byte nel file}."""
    if _leggi(f, 4) != b"GGUF" or _scalare(f, "<I") not in (2, 3):
        raise _Illeggibile("non è un GGUF v2 o v3")
    n_tensori, n_chiavi = _scalare(f, "<Q"), _scalare(f, "<Q")
    if not 0 < n_tensori <= MAX_TENSORI or n_chiavi > MAX_CHIAVI:
        raise _Illeggibile("conteggi fuori misura")
    allineamento = ALLINEAMENTO
    for _ in range(n_chiavi):
        chiave = _stringa(f)
        valore = _valore(f, _scalare(f, "<I"))
        if chiave == b"general.alignment":
            allineamento = valore
        elif chiave == b"split.count" and isinstance(valore, int) and valore > 1:
            raise _Illeggibile("modello diviso in più file: qui ci sono solo alcuni tensori")
    if not isinstance(allineamento, int) or not 0 < allineamento <= 2 ** 20:
        raise _Illeggibile("allineamento non valido")
    posizioni = []
    for _ in range(n_tensori):
        nome = _stringa(f).decode("utf-8", "replace")
        dimensioni = _scalare(f, "<I")
        if dimensioni > 8:
            raise _Illeggibile("tensore con troppe dimensioni")
        _leggi(f, 8 * dimensioni + 4)                   # forme e tipo: non servono
        posizioni.append((_scalare(f, "<Q"), nome))
    inizio = -(-f.tell() // allineamento) * allineamento
    posizioni.sort()
    fine = dimensione_file - inizio
    if posizioni[-1][0] > fine:
        raise _Illeggibile("i tensori finiscono oltre il file")
    seguenti = [p for p, _ in posizioni[1:]] + [fine]
    return {nome: dopo - qui for (qui, nome), dopo in zip(posizioni, seguenti)}


def ripartizione(percorso) -> dict | None:
    """{"esperti", "ingresso", "resto"} in byte, o None se il file non si legge o non è un GGUF.

    «ingresso» sono le tabelle che llama.cpp tiene comunque nella RAM di sistema: gli embedding per
    strato, e quelli d'ingresso se il modello ha un'uscita separata (letto nei log di Ollama 0.40.21
    e 0.40.22: gpt-oss lascia in RAM 1105 MiB, esattamente token_embd). Senza uscita separata la
    stessa tabella serve anche in uscita, sulla scheda video, e resta nel «resto»."""
    percorso = Path(percorso)
    try:
        with open(percorso, "rb") as f:
            tensori = _tensori(f, percorso.stat().st_size)
    except (OSError, ValueError, struct.error, OverflowError):
        return None
    esito = {"esperti": 0, "ingresso": 0, "resto": 0}
    for nome, byte in tensori.items():
        if _ESPERTI.search(nome):
            esito["esperti"] += byte
        elif _TABELLE_CONDIZIONALI.search(nome):
            esito["ingresso"] += byte
        elif nome == "per_layer_token_embd.weight" or (nome == "token_embd.weight" and "output.weight" in tensori):
            esito["ingresso"] += byte
        else:
            esito["resto"] += byte
    return esito
