"""
Metodologie di valutazione del rischio come definizioni JSON dichiarative, validate qui e usate
dal programma per i calcoli: il modello stima i valori delle scale, il livello di rischio lo
ricava sempre il codice dalla matrice della definizione, mai dal testo del modello.

Una definizione (formato 1):
  id                 [a-z0-9_-], al massimo 48 caratteri (anche nome del file: niente percorsi)
  nome, descrizione  testi; versione e standard facoltativi
  fattori            facoltativi: stime da cui il programma ricava un asse. Scala (valori in ordine
                     crescente) oppure punteggio intero {"tipo": "punteggio", "min", "max"}
  assi               esattamente due scale (righe e colonne della matrice), valori in ordine
                     crescente [{"valore", "descrizione"}]. Un asse può essere «derivato»:
                     {"tipo": "matrice", "righe": fattore, "colonne": fattore, "matrice": {r: {c: valore}}}
                     oppure {"tipo": "media", "fattori": [punteggi], "soglie": [{"sotto": n, "valore"}, …, {"valore"}]}
  livelli_rischio    in ordine crescente [{"valore", "definizione"}]
  matrice            {valore del primo asse: {valore del secondo asse: livello}}: completa e
                     monotona (non scende mai salendo lungo un asse), come ogni tabella derivata
  campi_extra        facoltativi, per ogni rischio: {"tipo": "scelta", "valori"} (anche «derivato»
                     da un asse o fattore con una «mappa» completa, come il SAL) oppure
                     {"tipo": "testo", "citazioni": bool}
  colonne            facoltative: intestazioni della tabella (evento, elemento, minaccia, vulnerabilita, rischio)
  sezioni_rapporto   esattamente 6 {"titolo", "consegna"}: 1-3 e 5 sono testi scritti dal modello con
                     la loro consegna, la 4 è la tabella dei rischi, la 6 le informazioni da fornire
  istruzioni_dominio linee guida per il modello (vanno nell'estratto, con l'ancoraggio alle citazioni)
  esempio_guida      un esempio di ambito, solo con scenari fittizi
  fasi               facoltative: le fasi ordinate del documento (per esempio beni, scenari, valutazione,
                     trattamento). Ognuna {"id", "titolo", "consegna", "tipo", "prefisso"}: «testo» è una
                     sezione scritta, «elenco» un elenco di voci con identificativo PREFISSO-NN, «valutazione»
                     voci stimate con le scale e il livello dalla matrice, «verifica» voci con uno «stati» chiuso
                     (per esempio Conforme / Non conforme, o le classi di una norma) scelto fra quelli della fase.
                     Con le fasi il documento si scrive fase per fase (`regia_fasi.py`); senza, con la Regia 2.1
                     e le sei sezioni
  tipo_valutazione   facoltativo: «matrice» (predefinito, tutto come sopra) oppure «conformita» per le norme e i
                     framework che non usano una matrice a due assi (protezione dei dati, intelligenza artificiale,
                     sicurezza delle reti...). Senza matrice: niente fattori, assi, livelli, matrice né campi per
                     rischio (assenti o vuoti); le fasi sono obbligatorie e nessuna è «valutazione»; le sei sezioni
                     sono facoltative. Il programma controlla fasi, identificativi, stati e citazioni, mai una matrice

Le quattro integrate stanno in `metodologie/integrate/` e sono di sola lettura; quelle dell'utente
in `<cartella_dati>/metodologie_rischio/<id>.json`. Un file utente guasto si salta e si segnala,
non blocca né l'avvio né le altre.
"""
import copy
import json
import os
import re
import threading
import uuid
from pathlib import Path

FORMATO = 1
INTEGRATE = ("nist_800_30", "iso_27005", "owasp_risk", "do326a_356a_355a")
PREDEFINITA = "nist_800_30"
# L'id di prima (manifest, conversazioni e banchi): porta alla NIST.
ALIAS = {"nist-sp800-30r1": "nist_800_30"}
RISERVATI = frozenset(INTEGRATE) | frozenset(ALIAS)
CARTELLA_INTEGRATE = Path(__file__).parent / "metodologie" / "integrate"
SOTTOCARTELLA = "metodologie_rischio"
MAX_BYTE = 50 * 1024
MAX_PERSONALIZZATE = 50

ID = re.compile(r"[a-z0-9_-]{1,48}")
ID_CAMPO = re.compile(r"[a-z][a-z0-9_]{0,47}")
MIN_VALORI, MAX_VALORI = 2, 7
MAX_FATTORI, MAX_EXTRA = 8, 6
# Chiavi della riga che la regia usa già: un campo della definizione non può prenderle.
CHIAVI_RISERVATE = frozenset({
    "evento", "elemento", "minaccia", "threat_sources", "vulnerabilita", "motivazione", "stime_senza_base",
    "assunzioni", "dati_mancanti", "affermazioni_assenza", "superficie", "perche_evento", "controlli",
    "confine_incerto", "livello", "rischio", "valori", "extra", "id", "nome", "esiti", "valori_cambiati"})
CHIAVI = {"formato", "id", "nome", "descrizione", "versione", "standard", "fattori", "assi", "livelli_rischio",
          "matrice", "campi_extra", "colonne", "sezioni_rapporto", "istruzioni_dominio", "esempio_guida", "fasi",
          "tipo_valutazione"}
COLONNE = {"evento": "Scenario di minaccia", "elemento": "Elemento", "minaccia": "Fonte di minaccia",
           "vulnerabilita": "Vulnerabilità", "rischio": "Livello di rischio"}
NOMI_SEZIONI = ("Ambito", "Assunzioni", "Modello di rischio", "Tabella dei rischi", "Incertezze",
                "Informazioni da fornire")
SEZIONI_SCRITTE = (0, 1, 2, 4)          # le altre due le monta il programma
MAX_FASI = 12
TIPI_FASE = ("testo", "elenco", "valutazione", "verifica")
TIPI_VALUTAZIONE = ("matrice", "conformita")
MAX_STATI = 12
# Gli stati di una verifica quando la fonte non ne indica altri (verifica di conformità a requisiti).
STATI_CONFORMITA = ("Conforme", "Parzialmente conforme", "Non conforme", "Non applicabile")
PREFISSO = re.compile(r"[A-Z]{1,4}")
_CONTROLLO = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ErroreDefinizione(ValueError):
    """Definizione non valida o operazione non ammessa. `stato` è il codice HTTP da restituire."""

    def __init__(self, messaggio: str, stato: int = 400):
        super().__init__(messaggio)
        self.stato = stato


# ---------- validazione ----------

def _testo(o: dict, chiave: str, massimo: int, dove: str, *, obbligatorio=True, una_riga=True,
           cella=False, vuoto=False) -> str:
    v = o.get(chiave)
    if v is None and not obbligatorio:
        return ""
    if not isinstance(v, str):
        raise ErroreDefinizione(f"{dove}: «{chiave}» dev'essere un testo")
    v = v.strip()
    if not v and not vuoto:
        raise ErroreDefinizione(f"{dove}: «{chiave}» è vuoto")
    if len(v) > massimo:
        raise ErroreDefinizione(f"{dove}: «{chiave}» supera {massimo} caratteri")
    if _CONTROLLO.search(v) or (una_riga and ("\n" in v or "\r" in v)):
        raise ErroreDefinizione(f"{dove}: «{chiave}» dev'essere una riga sola, senza caratteri di controllo")
    if cella and "|" in v:
        raise ErroreDefinizione(f"{dove}: «{chiave}» non può contenere il carattere |, che spezzerebbe la tabella")
    return v


def _oggetto(o, dove: str, ammesse: set, obbligatorie: set = frozenset()) -> dict:
    if not isinstance(o, dict):
        raise ErroreDefinizione(f"{dove}: dev'essere un oggetto")
    ignote = sorted(set(o) - ammesse)
    if ignote:
        raise ErroreDefinizione(f"{dove}: voci sconosciute: {', '.join(ignote)}")
    mancanti = sorted(obbligatorie - set(o))
    if mancanti:
        raise ErroreDefinizione(f"{dove}: mancano {', '.join(mancanti)}")
    return o


def _lista(o, dove: str, minimo: int, massimo: int) -> list:
    if not isinstance(o, list) or not minimo <= len(o) <= massimo:
        raise ErroreDefinizione(f"{dove}: servono da {minimo} a {massimo} voci")
    return o


def _id_campo(o: dict, dove: str, visti: set) -> str:
    i = o.get("id")
    if not isinstance(i, str) or not ID_CAMPO.fullmatch(i):
        raise ErroreDefinizione(f"{dove}: «id» con lettere minuscole, cifre e _, al massimo 48, iniziale una lettera")
    if i in CHIAVI_RISERVATE:
        raise ErroreDefinizione(f"{dove}: «{i}» è un nome riservato")
    if i in visti:
        raise ErroreDefinizione(f"{dove}: «{i}» è già usato da un altro campo")
    visti.add(i)
    return i


def _valori_scala(lista, dove: str) -> list[dict]:
    voci, visti = [], set()
    for n, v in enumerate(_lista(lista, f"{dove}, valori", MIN_VALORI, MAX_VALORI), 1):
        w = f"{dove}, valore {n}"
        _oggetto(v, w, {"valore", "descrizione"}, {"valore"})
        valore = _testo(v, "valore", 40, w, cella=True)
        if valore.lower() in visti:
            raise ErroreDefinizione(f"{dove}: il valore «{valore}» è ripetuto")
        visti.add(valore.lower())
        voci.append({"valore": valore, "descrizione": _testo(v, "descrizione", 300, w, obbligatorio=False, vuoto=True)})
    return voci


def _nomi(scala: dict) -> list[str]:
    return [v["valore"] for v in scala["valori"]]


def _tabella(t, righe: list[str], colonne: list[str], ammessi: list[str], dove: str) -> dict:
    """Una tabella completa {riga: {colonna: valore}} con valori fra gli ammessi, monotona: salendo
    lungo righe o colonne (in ordine crescente) il valore non scende mai."""
    if not isinstance(t, dict):
        raise ErroreDefinizione(f"{dove}: dev'essere una tabella")
    if set(t) != set(righe):
        mancano, troppo = [r for r in righe if r not in t], [r for r in t if r not in righe]
        raise ErroreDefinizione(f"{dove}: le righe devono essere esattamente {', '.join(righe)}"
                                + (f"; mancano: {', '.join(mancano)}" if mancano else "")
                                + (f"; in più: {', '.join(map(str, troppo))}" if troppo else ""))
    pos = {v: i for i, v in enumerate(ammessi)}
    out = {}
    for r in righe:
        riga = t[r]
        if not isinstance(riga, dict) or set(riga) != set(colonne):
            mancano = [c for c in colonne if not isinstance(riga, dict) or c not in riga]
            raise ErroreDefinizione(f"{dove}: la riga «{r}» deve avere esattamente le colonne {', '.join(colonne)}"
                                    + (f"; manca la casella «{r}» × «{mancano[0]}»" if mancano else ""))
        for c in colonne:
            if riga[c] not in pos:
                raise ErroreDefinizione(f"{dove}: la casella «{r}» × «{c}» vale «{riga[c]}», che non è fra {', '.join(ammessi)}")
        out[r] = {c: riga[c] for c in colonne}
    for i, r in enumerate(righe):
        for j, c in enumerate(colonne):
            if i and pos[out[r][c]] < pos[out[righe[i - 1]][c]]:
                raise ErroreDefinizione(f"{dove}: la casella «{r}» × «{c}» è più bassa di quella della riga prima "
                                        f"(«{righe[i - 1]}»): salendo la scala il livello non può scendere")
            if j and pos[out[r][c]] < pos[out[r][colonne[j - 1]]]:
                raise ErroreDefinizione(f"{dove}: la casella «{r}» × «{c}» è più bassa di quella della colonna prima "
                                        f"(«{colonne[j - 1]}»): salendo la scala il livello non può scendere")
    return out


def _fattore(f, n: int, visti: set) -> dict:
    dove = f"fattore {n}"
    _oggetto(f, dove, {"id", "nome", "etichetta", "descrizione", "tipo", "valori", "min", "max"}, {"id", "nome"})
    out = {"id": _id_campo(f, dove, visti), "nome": _testo(f, "nome", 60, dove, cella=True),
           "etichetta": _testo(f, "etichetta", 60, dove, obbligatorio=False, cella=True, vuoto=True),
           "descrizione": _testo(f, "descrizione", 300, dove, obbligatorio=False, vuoto=True),
           "tipo": f.get("tipo", "scala")}
    if out["tipo"] == "scala":
        if "min" in f or "max" in f:
            raise ErroreDefinizione(f"{dove}: «min» e «max» valgono solo per un punteggio")
        out["valori"] = _valori_scala(f.get("valori"), f"fattore «{out['nome']}»")
    elif out["tipo"] == "punteggio":
        lo, hi = f.get("min"), f.get("max")
        if "valori" in f or not all(isinstance(x, int) and not isinstance(x, bool) for x in (lo, hi)) \
                or not 0 <= lo < hi <= 100:
            raise ErroreDefinizione(f"{dove}: un punteggio vuole «min» e «max» interi, 0 ≤ min < max ≤ 100, e niente «valori»")
        out["min"], out["max"] = lo, hi
    else:
        raise ErroreDefinizione(f"{dove}: «tipo» è «scala» o «punteggio»")
    return out


def _derivazione(der, asse: dict, fattori: dict) -> dict:
    dove = f"asse «{asse['nome']}», calcolo"
    if not isinstance(der, dict) or der.get("tipo") not in ("matrice", "media"):
        raise ErroreDefinizione(f"{dove}: «tipo» è «matrice» o «media»")
    if der["tipo"] == "matrice":
        _oggetto(der, dove, {"tipo", "righe", "colonne", "matrice"}, {"righe", "colonne", "matrice"})
        r, c = fattori.get(der["righe"]), fattori.get(der["colonne"])
        if not r or not c or r["tipo"] != "scala" or c["tipo"] != "scala" or r is c:
            raise ErroreDefinizione(f"{dove}: «righe» e «colonne» sono due fattori diversi di tipo scala")
        return {"tipo": "matrice", "righe": r["id"], "colonne": c["id"],
                "matrice": _tabella(der["matrice"], _nomi(r), _nomi(c), _nomi(asse), dove)}
    _oggetto(der, dove, {"tipo", "fattori", "soglie"}, {"fattori", "soglie"})
    ids = _lista(der["fattori"], f"{dove}, fattori", 1, MAX_FATTORI)
    if len(set(map(str, ids))) != len(ids) or any(fattori.get(i, {}).get("tipo") != "punteggio" for i in ids):
        raise ErroreDefinizione(f"{dove}: «fattori» sono fattori diversi di tipo punteggio")
    lo = min(fattori[i]["min"] for i in ids)
    hi = max(fattori[i]["max"] for i in ids)
    soglie = _lista(der["soglie"], f"{dove}, soglie", len(asse["valori"]), len(asse["valori"]))
    out, prima = [], lo
    for n, s in enumerate(soglie):
        ultima = n == len(soglie) - 1
        _oggetto(s, f"{dove}, soglia {n + 1}", {"sotto", "valore"} - ({"sotto"} if ultima else set()),
                 {"valore"} | (set() if ultima else {"sotto"}))
        if s["valore"] != asse["valori"][n]["valore"]:
            raise ErroreDefinizione(f"{dove}: le soglie seguono i valori dell'asse in ordine; la {n + 1}ª dev'essere «{asse['valori'][n]['valore']}»")
        if not ultima:
            sotto = s["sotto"]
            if not isinstance(sotto, (int, float)) or isinstance(sotto, bool) or not prima < sotto <= hi:
                raise ErroreDefinizione(f"{dove}: «sotto» delle soglie cresce, fra {lo} e {hi}")
            prima = sotto
            out.append({"sotto": sotto, "valore": s["valore"]})
        else:
            out.append({"valore": s["valore"]})
    return {"tipo": "media", "fattori": list(ids), "soglie": out}


def _asse(a, n: int, visti: set, fattori: dict) -> dict:
    dove = f"scala {n}"
    _oggetto(a, dove, {"id", "nome", "etichetta", "descrizione", "valori", "derivato"}, {"id", "nome", "valori"})
    out = {"id": _id_campo(a, dove, visti), "nome": _testo(a, "nome", 60, dove, cella=True),
           "etichetta": _testo(a, "etichetta", 60, dove, obbligatorio=False, cella=True, vuoto=True),
           "descrizione": _testo(a, "descrizione", 300, dove, obbligatorio=False, vuoto=True)}
    out["valori"] = _valori_scala(a.get("valori"), f"scala «{out['nome']}»")
    if "derivato" in a:
        out["derivato"] = _derivazione(a["derivato"], out, fattori)
    return out


def _extra(c, n: int, visti: set, scale: dict) -> dict:
    dove = f"campo per rischio {n}"
    _oggetto(c, dove, {"id", "etichetta", "descrizione", "tipo", "valori", "citazioni", "derivato"},
             {"id", "etichetta", "tipo"})
    out = {"id": _id_campo(c, dove, visti), "etichetta": _testo(c, "etichetta", 60, dove, cella=True),
           "descrizione": _testo(c, "descrizione", 400, dove, obbligatorio=False, vuoto=True), "tipo": c["tipo"]}
    if c["tipo"] == "testo":
        if "valori" in c or "derivato" in c:
            raise ErroreDefinizione(f"{dove}: un campo di testo non ha «valori» né «derivato»")
        if not isinstance(c.get("citazioni", False), bool):
            raise ErroreDefinizione(f"{dove}: «citazioni» è true o false")
        out["citazioni"] = c.get("citazioni", False)
        return out
    if c["tipo"] != "scelta" or "citazioni" in c:
        raise ErroreDefinizione(f"{dove}: «tipo» è «scelta» (con «valori») o «testo» (con «citazioni»)")
    valori = _lista(c.get("valori"), f"{dove}, valori", MIN_VALORI, 12)
    for v in valori:
        if not isinstance(v, str) or not v.strip() or len(v) > 40 or "|" in v or "\n" in v:
            raise ErroreDefinizione(f"{dove}: ogni valore è un testo breve di una riga, senza |")
    out["valori"] = [v.strip() for v in valori]
    if len({v.lower() for v in out["valori"]}) != len(out["valori"]):
        raise ErroreDefinizione(f"{dove}: valori ripetuti")
    if "derivato" in c:
        der = _oggetto(c["derivato"], f"{dove}, calcolo", {"da", "mappa"}, {"da", "mappa"})
        sorgente = scale.get(der["da"])
        if sorgente is None or sorgente.get("tipo", "scala") != "scala":
            raise ErroreDefinizione(f"{dove}: «da» è una scala o un fattore di tipo scala")
        mappa = der["mappa"]
        if not isinstance(mappa, dict) or set(mappa) != set(_nomi(sorgente)) or \
                any(v not in out["valori"] for v in mappa.values()):
            raise ErroreDefinizione(f"{dove}: «mappa» assegna un valore fra {', '.join(out['valori'])} a ognuno "
                                    f"di {', '.join(_nomi(sorgente))}")
        out["derivato"] = {"da": der["da"], "mappa": {k: mappa[k] for k in _nomi(sorgente)}}
    return out


def _stati(lista, dove: str) -> list[dict]:
    """Gli stati chiusi di una fase «verifica»: testi brevi o {"valore", "definizione"}, diversi fra loro."""
    voci, visti = [], set()
    for n, v in enumerate(_lista(lista, f"{dove}, stati", MIN_VALORI, MAX_STATI), 1):
        w = f"{dove}, stato {n}"
        if isinstance(v, str):
            v = {"valore": v}
        _oggetto(v, w, {"valore", "definizione"}, {"valore"})
        valore = _testo(v, "valore", 40, w, cella=True)
        if valore.lower() in visti:
            raise ErroreDefinizione(f"{dove}: lo stato «{valore}» è ripetuto")
        visti.add(valore.lower())
        voci.append({"valore": valore, "definizione": _testo(v, "definizione", 300, w, obbligatorio=False, vuoto=True)})
    return voci


def _fasi(lista, con_matrice: bool = True) -> list[dict]:
    """Le fasi ordinate: titoli e prefissi diversi fra loro, un prefisso per le fasi che danno voci, gli stati
    per le verifiche; senza matrice nessuna fase «valutazione»."""
    out, visti, prefissi = [], set(), set()
    for n, f in enumerate(_lista(lista, "fasi", 0 if con_matrice else 1, MAX_FASI), 1):
        dove = f"fase {n}"
        _oggetto(f, dove, {"id", "titolo", "consegna", "tipo", "prefisso", "stati"}, {"id", "titolo", "consegna"})
        i = f.get("id")
        if not isinstance(i, str) or not ID_CAMPO.fullmatch(i) or i in visti:
            raise ErroreDefinizione(f"{dove}: «id» con lettere minuscole, cifre e _, iniziale una lettera, diverso "
                                    "da quello delle altre fasi")
        visti.add(i)
        titolo = _testo(f, "titolo", 100, dove)
        if "#" in titolo or "|" in titolo:
            raise ErroreDefinizione(f"{dove}: il titolo non può contenere # né |")
        tipo = f.get("tipo", "testo")
        if tipo not in TIPI_FASE:
            raise ErroreDefinizione(f"{dove}: «tipo» è uno fra {', '.join(TIPI_FASE)}")
        if tipo == "valutazione" and not con_matrice:
            raise ErroreDefinizione(f"{dove}: una metodologia senza matrice non ha fasi «valutazione» (servono scale e "
                                    "matrice): usa «verifica» con i suoi stati")
        voce = {"id": i, "titolo": titolo, "consegna": _testo(f, "consegna", 800, dove, una_riga=False), "tipo": tipo}
        if tipo != "testo":
            prefisso = f.get("prefisso")
            if not isinstance(prefisso, str) or not PREFISSO.fullmatch(prefisso) or prefisso in prefissi:
                raise ErroreDefinizione(f"{dove}: «prefisso» da 1 a 4 lettere maiuscole, diverso da quello delle "
                                        "altre fasi (diventa l'inizio degli identificativi, come R-01)")
            prefissi.add(prefisso)
            voce["prefisso"] = prefisso
        elif "prefisso" in f and f["prefisso"] not in (None, ""):
            raise ErroreDefinizione(f"{dove}: una fase di solo testo non ha «prefisso»")
        if tipo == "verifica":
            voce["stati"] = _stati(f.get("stati"), dove)
        elif "stati" in f:
            raise ErroreDefinizione(f"{dove}: solo una fase «verifica» ha «stati»")
        out.append(voce)
    return out


def valida(dati) -> dict:
    """La definizione normalizzata (testi ripuliti, solo le voci note) oppure ErroreDefinizione con il
    primo problema, in parole che l'utente capisce."""
    tipo = dati.get("tipo_valutazione", "matrice") if isinstance(dati, dict) else "matrice"
    if tipo not in TIPI_VALUTAZIONE:
        raise ErroreDefinizione("«tipo_valutazione» è «matrice» (scale e matrice di rischio) o «conformita» (senza "
                                "matrice: fasi, verifiche e stati)")
    con_matrice = tipo == "matrice"
    d = _oggetto(dati, "metodologia", CHIAVI, {"id", "nome", "descrizione"} | (
        {"assi", "livelli_rischio", "matrice", "sezioni_rapporto"} if con_matrice else set()))
    if d.get("formato", FORMATO) != FORMATO:
        raise ErroreDefinizione(f"formato {d.get('formato')!r} non supportato (questa versione legge il formato {FORMATO})")
    mid = d.get("id")
    if not isinstance(mid, str) or not ID.fullmatch(mid):
        raise ErroreDefinizione("«id»: da 1 a 48 caratteri fra lettere minuscole, cifre, - e _")
    out = {"formato": FORMATO, "id": mid,
           "nome": _testo(d, "nome", 120, "metodologia"),
           "descrizione": _testo(d, "descrizione", 600, "metodologia", una_riga=False),
           "versione": _testo(d, "versione", 40, "metodologia", obbligatorio=False, vuoto=True),
           "standard": _testo(d, "standard", 120, "metodologia", obbligatorio=False, vuoto=True)}
    if not con_matrice:
        return _valida_conformita(d, out)
    visti: set = set()
    fattori = [_fattore(f, n, visti) for n, f in enumerate(_lista(d.get("fattori", []), "fattori", 0, MAX_FATTORI), 1)]
    per_id = {f["id"]: f for f in fattori}
    assi = [_asse(a, n, visti, per_id) for n, a in enumerate(_lista(d["assi"], "scale (assi)", 2, 2), 1)]
    livelli, visti_l = [], set()
    for n, v in enumerate(_lista(d["livelli_rischio"], "livelli di rischio", MIN_VALORI, MAX_VALORI), 1):
        w = f"livello di rischio {n}"
        _oggetto(v, w, {"valore", "definizione"}, {"valore"})
        valore = _testo(v, "valore", 40, w, cella=True)
        if valore.lower() in visti_l:
            raise ErroreDefinizione(f"livelli di rischio: «{valore}» è ripetuto")
        visti_l.add(valore.lower())
        livelli.append({"valore": valore, "definizione": _testo(v, "definizione", 300, w, obbligatorio=False, vuoto=True)})
    matrice = _tabella(d["matrice"], _nomi(assi[0]), _nomi(assi[1]), [v["valore"] for v in livelli], "matrice")
    scale = per_id | {a["id"]: a for a in assi}
    extra = [_extra(c, n, visti, scale) for n, c in enumerate(_lista(d.get("campi_extra", []), "campi per rischio",
                                                                         0, MAX_EXTRA), 1)]
    out |= {"fattori": fattori, "assi": assi, "livelli_rischio": livelli, "matrice": matrice, "campi_extra": extra,
            "colonne": _colonne_def(d), "sezioni_rapporto": _sezioni(d["sezioni_rapporto"]), **_guide(d)}
    fasi = _fasi(d.get("fasi", []))
    if fasi:                    # senza fasi la definizione resta identica a prima (file esportati compresi)
        out["fasi"] = fasi
    return _entro_il_tetto(out)


def _colonne_def(d: dict) -> dict:
    colonne_ = _oggetto(d.get("colonne", {}), "colonne", set(COLONNE))
    return {k: _testo(colonne_, k, 60, "colonne", cella=True) for k in COLONNE if k in colonne_}


def _sezioni(lista, facoltative: bool = False) -> list[dict]:
    """Le sei sezioni della Regia 2.1; senza matrice sono facoltative (o tutte e sei o nessuna)."""
    if facoltative and lista == []:
        return []
    sezioni = []
    for n, s in enumerate(_lista(lista, "sezioni del rapporto" + (" (tutte e sei o nessuna)" if facoltative else ""), 6, 6)):
        w = f"sezione {n + 1} ({NOMI_SEZIONI[n]})"
        _oggetto(s, w, {"titolo", "consegna"}, {"titolo"})
        titolo = _testo(s, "titolo", 100, w)
        if "#" in titolo:
            raise ErroreDefinizione(f"{w}: il titolo non può contenere #")
        consegna = _testo(s, "consegna", 600, w, obbligatorio=n in SEZIONI_SCRITTE, una_riga=False,
                          vuoto=n not in SEZIONI_SCRITTE)
        sezioni.append({"titolo": titolo, "consegna": consegna})
    return sezioni


def _guide(d: dict) -> dict:
    return {"istruzioni_dominio": _testo(d, "istruzioni_dominio", 4000, "metodologia", obbligatorio=False,
                                         una_riga=False, vuoto=True),
            "esempio_guida": _testo(d, "esempio_guida", 1000, "metodologia", obbligatorio=False, una_riga=False,
                                    vuoto=True)}


def _entro_il_tetto(out: dict) -> dict:
    if len(serializza(out).encode("utf-8")) > MAX_BYTE:
        raise ErroreDefinizione(f"la metodologia supera {MAX_BYTE // 1024} KB", 413)
    return out


def _vuoto(v) -> bool:
    return v is None or v == [] or v == {}


def _valida_conformita(d: dict, out: dict) -> dict:
    """Una metodologia senza matrice: niente scale né livelli da stimare, solo fasi (obbligatorie), verifiche con
    stati chiusi e citazioni. Le voci della matrice restano vuote nella definizione, così il codice che le legge
    (stime, tabelle) trova elenchi vuoti invece di chiavi mancanti."""
    piene = [k for k in ("fattori", "assi", "livelli_rischio", "matrice", "campi_extra") if not _vuoto(d.get(k))]
    if piene:
        raise ErroreDefinizione(f"una metodologia senza matrice non ha {', '.join(piene)}: togli queste voci oppure "
                                "scegli il tipo con scala e matrice")
    out |= {"tipo_valutazione": "conformita", "fattori": [], "assi": [], "livelli_rischio": [], "matrice": {},
            "campi_extra": [], "colonne": _colonne_def(d),
            "sezioni_rapporto": _sezioni(d.get("sezioni_rapporto") or [], True), **_guide(d)}
    if _vuoto(d.get("fasi")):
        raise ErroreDefinizione("una metodologia senza matrice vuole le fasi del documento (almeno una)")
    out["fasi"] = _fasi(d["fasi"], con_matrice=False)
    return _entro_il_tetto(out)


def con_matrice(d: dict) -> bool:
    return d.get("tipo_valutazione", "matrice") == "matrice"


def serializza(d: dict) -> str:
    return json.dumps(d, ensure_ascii=False, indent=1)


# ---------- calcoli deterministici ----------

def campi_stimati(d: dict) -> list[dict]:
    """Le stime che dà il modello: i fattori e gli assi non derivati, in quest'ordine."""
    return list(d["fattori"]) + [a for a in d["assi"] if "derivato" not in a]


def extra_del_modello(d: dict) -> list[dict]:
    return [c for c in d["campi_extra"] if "derivato" not in c]


def scale_in_tabella(d: dict) -> list[dict]:
    return list(d["fattori"]) + list(d["assi"])


def valore_stima(campo: dict, v):
    """Il valore di una stima se è ammesso, altrimenti ValueError con i valori ammessi (il messaggio
    torna al modello perché corregga)."""
    if campo.get("tipo") == "punteggio":
        if isinstance(v, str) and re.fullmatch(r"\s*-?\d+\s*", v):
            v = int(v)
        if not isinstance(v, int) or isinstance(v, bool) or not campo["min"] <= v <= campo["max"]:
            raise ValueError(f"'{campo['id']}' = {v!r} non è ammesso: un intero da {campo['min']} a {campo['max']}")
        return v
    if v not in _nomi(campo):
        raise ValueError(f"'{campo['id']}' = {v!r} non è ammesso; valori ammessi: {', '.join(_nomi(campo))}. È una "
                         "stima obbligatoria dell'analista, non un dato della documentazione: scegli il valore più "
                         "plausibile e dichiara l'assunzione nella motivazione")
    return v


def calcola(d: dict, stime: dict) -> dict:
    """Dalle stime del modello: {"valori": {ogni fattore e asse: valore}, "livello": livello di rischio,
    "extra": {campi derivati: valore}}. Solo tabelle e soglie della definizione."""
    valori = {c["id"]: valore_stima(c, stime.get(c["id"])) for c in campi_stimati(d)}
    for a in d["assi"]:
        der = a.get("derivato")
        if der is None:
            continue
        if der["tipo"] == "matrice":
            valori[a["id"]] = der["matrice"][valori[der["righe"]]][valori[der["colonne"]]]
        else:
            media = sum(valori[f] for f in der["fattori"]) / len(der["fattori"])
            valori[a["id"]] = next(s["valore"] for s in der["soglie"] if "sotto" not in s or media < s["sotto"])
    primo, secondo = (a["id"] for a in d["assi"])
    extra = {c["id"]: c["derivato"]["mappa"][valori[c["derivato"]["da"]]]
             for c in d["campi_extra"] if "derivato" in c}
    return {"valori": valori, "livello": d["matrice"][valori[primo]][valori[secondo]], "extra": extra}


# ---------- testi per il modello ----------

def colonne(d: dict) -> dict:
    return COLONNE | d.get("colonne", {})


def _scala_testo(s: dict) -> str:
    nome = s["nome"] + (f" ({s['etichetta']})" if s.get("etichetta") and s["etichetta"] != s["nome"] else "")
    if s.get("tipo") == "punteggio":
        return f"- {nome}: intero da {s['min']} a {s['max']}. {s.get('descrizione', '')}".rstrip()
    valori = "; ".join(v["valore"] + (f" = {v['descrizione'].rstrip('.')}" if v.get("descrizione") else "")
                       for v in s["valori"])
    testa = f"- {nome}" + (f": {s['descrizione']}" if s.get("descrizione") else "")
    return f"{testa}\n  Valori, dal più basso al più alto: {valori}"


def _tabella_testo(titolo: str, t: dict, righe: list[str], colonne_: list[str]) -> str:
    larga = max(map(len, righe))
    return "\n".join([titolo + f" (colonne: {', '.join(colonne_)})."]
                     + [f"{r.ljust(larga)} -> " + ", ".join(t[r][c] for c in colonne_) for r in reversed(righe)])


def estratto(d: dict) -> str:
    """L'estratto della metodologia che la regia mette in ogni prompt, dopo la richiesta."""
    p = [d["nome"] + (f" ({d['standard']})" if d.get("standard") else "") + " — estratto per questo compito."]
    p += ["", d["descrizione"], "", "Scale che stimi tu (valori ammessi, dal più basso al più alto):"]
    p += [_scala_testo(s) for s in campi_stimati(d)]
    derivati = [a for a in d["assi"] if "derivato" in a]
    p += ["", "Calcoli che fa il programma, non tu:"]
    for a in derivati:
        der = a["derivato"]
        p.append(_scala_testo(a))
        if der["tipo"] == "matrice":
            r, c = (next(f for f in d["fattori"] if f["id"] == der[k]) for k in ("righe", "colonne"))
            p.append(_tabella_testo(f"{a['nome']}: righe = {r['nome']}, colonne = {c['nome']}", der["matrice"],
                                    _nomi(r), _nomi(c)))
        else:
            nomi = ", ".join(next(f["nome"] for f in d["fattori"] if f["id"] == i) for i in der["fattori"])
            soglie = "; ".join((f"sotto {s['sotto']}: " if "sotto" in s else "altrimenti: ") + s["valore"]
                               for s in der["soglie"])
            p.append(f"{a['nome']}: media di {nomi}. {soglie}.")
    primo, secondo = d["assi"]
    livelli = "; ".join(v["valore"] + (f" = {v['definizione'].rstrip('.')}" if v.get("definizione") else "")
                        for v in d["livelli_rischio"])
    p.append(f"- {colonne(d)['rischio']}, dal più basso al più alto: {livelli}")
    p.append(_tabella_testo(f"{colonne(d)['rischio']}: righe = {primo['nome']}, colonne = {secondo['nome']}",
                            d["matrice"], _nomi(primo), _nomi(secondo)))
    for c in d["campi_extra"]:
        if "derivato" in c:
            sorgente = next(s for s in scale_in_tabella(d) if s["id"] == c["derivato"]["da"])
            mappa = ", ".join(f"{k} -> {v}" for k, v in c["derivato"]["mappa"].items())
            p.append(f"- {c['etichetta']}: dal valore di {sorgente['nome']}: {mappa}. {c.get('descrizione', '')}".rstrip())
    altri = extra_del_modello(d)
    if altri:
        p += ["", "Altri campi che compili per ogni rischio:"]
        for c in altri:
            cosa = ("uno fra " + ", ".join(c["valori"])) if c["tipo"] == "scelta" else "testo"
            p.append(f"- {c['etichetta']} ({cosa}). {c.get('descrizione', '')}".rstrip())
    p += ["", "Sezioni del rapporto: " + "; ".join(f"{i}. {s['titolo']}" for i, s in enumerate(d["sezioni_rapporto"], 1))
          + ". La 4 è la tabella dei rischi, la 6 l'elenco delle informazioni da fornire."]
    if d.get("istruzioni_dominio"):
        p += ["", "Istruzioni di dominio (valgono insieme alle regole sulle citazioni, non al loro posto):",
              d["istruzioni_dominio"]]
    return "\n".join(p)


def _una_riga(testo: str, massimo: int) -> str:
    return re.sub(r"\s+", " ", testo or "").strip()[:massimo]


RICHIESTA = """Sei un analista di sicurezza. Applica la metodologia {nome} (estratto sotto) al sistema
descritto dalla documentazione allegata ({sistema}), limitandoti a questo ambito: {ambito}
Scrivi in italiano una porzione di rapporto di valutazione del rischio con
esattamente queste sezioni, in quest'ordine, come titoli Markdown di livello 2:
{sezioni}
Regole:
- La sezione 4 è una tabella Markdown con una riga per scenario di rischio e
  queste colonne: {colonne}.
- Nelle colonne a scala usa solo i valori ammessi dall'estratto. {calcolati}
  si ricavano dalle tabelle dell'estratto.
- Ogni affermazione sul sistema deve citare la documentazione nel formato
  [fonte: file "frase copiata alla lettera dal file"].
  La frase dev'essere identica al testo del file e non deve contenere il
  carattere |, che spezzerebbe la tabella. Nella tabella, la
  colonna {vulnerabilita} ha almeno una citazione per riga.
- Non attribuire al sistema protezioni che la documentazione non descrive.
  Se una protezione non è documentata, dillo come assenza.
- Le informazioni che non sono né nella documentazione né in questa
  richiesta (per esempio data, team, missione, tolleranza al rischio)
  non vanno inventate: scrivi [DA FORNIRE: che cosa] e elencale nella
  sezione 6.
"""


def intestazioni(d: dict) -> list[str]:
    c = colonne(d)
    return ([c["evento"], c["elemento"], c["minaccia"], c["vulnerabilita"]] + [s["nome"] for s in scale_in_tabella(d)]
            + [x["etichetta"] for x in d["campi_extra"]] + [c["rischio"]])


def richiesta(d: dict, sistema: str, ambito: str) -> str:
    """La richiesta della regia per questa metodologia: stessa forma di quella NIST del banco A, con
    sezioni, colonne e calcoli della definizione. I titoli «## » dell'ambito si neutralizzano (una riga
    sola): la regia conta esattamente sei sezioni."""
    sistema, ambito = _una_riga(sistema, 200), _una_riga(ambito, 4000)
    if not sistema or not ambito:
        raise ErroreDefinizione("servono il nome del sistema e l'ambito della valutazione")
    calcolati = [a["nome"] for a in d["assi"] if "derivato" in a] + [c["etichetta"] for c in d["campi_extra"]
                                                                    if "derivato" in c] + [colonne(d)["rischio"]]
    return RICHIESTA.format(nome=d["nome"], sistema=sistema, ambito=ambito,
                            sezioni="\n".join(f"## {i}. {s['titolo']}" for i, s in enumerate(d["sezioni_rapporto"], 1)),
                            colonne=", ".join(intestazioni(d)), calcolati=", ".join(calcolati),
                            vulnerabilita=colonne(d)["vulnerabilita"])


# ---------- integrate e archivio dell'utente ----------

_INTEGRATE: dict | None = None


def integrate() -> dict[str, dict]:
    """Le quattro integrate, validate una volta. Una integrata non valida è un difetto del programma:
    l'errore sale (i test lo vedono subito)."""
    global _INTEGRATE
    if _INTEGRATE is None:
        lette = {}
        for mid in INTEGRATE:
            d = valida(json.loads((CARTELLA_INTEGRATE / f"{mid}.json").read_text(encoding="utf-8")))
            if d["id"] != mid:
                raise ErroreDefinizione(f"integrata {mid}: «id» {d['id']} diverso dal nome del file")
            lette[mid] = d
        _INTEGRATE = lette
    return _INTEGRATE


def risolvi(mid: str) -> str:
    return ALIAS.get(mid, mid)


MODELLO_VUOTO = {
    "formato": FORMATO, "id": "", "nome": "", "descrizione": "Metodologia personalizzata.", "versione": "",
    "standard": "",
    "assi": [
        {"id": "probabilita", "nome": "Probabilità", "valori": [
            {"valore": "Bassa", "descrizione": ""}, {"valore": "Media", "descrizione": ""},
            {"valore": "Alta", "descrizione": ""}]},
        {"id": "impatto", "nome": "Impatto", "valori": [
            {"valore": "Basso", "descrizione": ""}, {"valore": "Medio", "descrizione": ""},
            {"valore": "Alto", "descrizione": ""}]}],
    "livelli_rischio": [{"valore": "Basso", "definizione": ""}, {"valore": "Medio", "definizione": ""},
                        {"valore": "Alto", "definizione": ""}],
    "matrice": {"Bassa": {"Basso": "Basso", "Medio": "Basso", "Alto": "Medio"},
                "Media": {"Basso": "Basso", "Medio": "Medio", "Alto": "Alto"},
                "Alta": {"Basso": "Medio", "Medio": "Alto", "Alto": "Alto"}},
    "campi_extra": [],
    "sezioni_rapporto": [
        {"titolo": "Ambito e confine", "consegna": "Descrivi oggetto, elementi inclusi ed esclusi e confine."},
        {"titolo": "Assunzioni e vincoli", "consegna": "Elenca assunzioni e vincoli; distingui ciò che la "
         "documentazione non descrive (non documentato) da ciò che assumi assente."},
        {"titolo": "Modello di rischio e approccio", "consegna": "Descrivi le scale usate, la matrice che dà il "
         "livello di rischio e come hai scelto i valori."},
        {"titolo": "Valutazione dei rischi", "consegna": ""},
        {"titolo": "Incertezze", "consegna": "Descrivi le incertezze principali e come influenzano le decisioni."},
        {"titolo": "Informazioni da fornire", "consegna": ""}],
    "istruzioni_dominio": "",
    "esempio_guida": ""}


def _matrice_per_somma(righe: list[str], colonne: list[str], livelli: list[str]) -> dict:
    """La matrice «a somma di indici»: monotona per costruzione (come il suggerimento della pagina)."""
    n1, n2, k = len(righe), len(colonne), len(livelli)
    return {r: {c: livelli[round((i + j) / max(1, n1 + n2 - 2) * (k - 1))] for j, c in enumerate(colonne)}
            for i, r in enumerate(righe)}


def _scala(nome_id: str, nome: str, valori: list[str]) -> dict:
    return {"id": nome_id, "nome": nome, "valori": [{"valore": v, "descrizione": ""} for v in valori]}


_P5 = ["Rara", "Improbabile", "Possibile", "Probabile", "Quasi certa"]
_I5 = ["Trascurabile", "Minore", "Moderato", "Grave", "Critico"]
_L4 = ["Basso", "Medio", "Alto", "Molto alto"]
MODELLO_5X5 = copy.deepcopy(MODELLO_VUOTO) | {
    "descrizione": "Metodologia personalizzata con scale a cinque valori.",
    "assi": [_scala("probabilita", "Probabilità", _P5), _scala("impatto", "Impatto", _I5)],
    "livelli_rischio": [{"valore": v, "definizione": ""} for v in _L4],
    # Punteggio probabilità × impatto (1-25), la forma più diffusa delle matrici 5×5: fino a 4 Basso, fino a 9
    # Medio, fino a 16 Alto, oltre Molto alto. Monotona per costruzione.
    "matrice": {p: {i: _L4[sum((x + 1) * (y + 1) > soglia for soglia in (4, 9, 16))] for y, i in enumerate(_I5)}
                for x, p in enumerate(_P5)}}

# L'esempio scaricabile dalla pagina: una metodologia a fasi, solo con nomi di fantasia. Valida per costruzione
# (lo verifica un test) e importabile così com'è.
ESEMPIO = copy.deepcopy(MODELLO_VUOTO) | {
    "id": "esempio_fasi", "nome": "Esempio — analisi a fasi (fittizia)", "versione": "1",
    "descrizione": "Esempio di configurazione: beni da proteggere, scenari di minaccia, valutazione con la matrice "
                   "3×3 e trattamento. Modificalo e importalo per partire.",
    "istruzioni_dominio": "Considera solo le interfacce descritte nei documenti. Ogni scenario nomina il bene che "
                          "colpisce. Le stime sono un giudizio dell'analista e vanno motivate.",
    "esempio_guida": "Valuta l'aggiornamento del software e l'accesso di manutenzione del sistema fittizio «Demo-1»; "
                     "escludi la rete degli ospiti.",
    "fasi": [
        {"id": "beni", "titolo": "Beni da proteggere", "tipo": "elenco", "prefisso": "B",
         "consegna": "Elenca i beni del sistema da proteggere (dati, funzioni, componenti) con una breve descrizione."},
        {"id": "scenari", "titolo": "Scenari di minaccia", "tipo": "elenco", "prefisso": "S",
         "consegna": "Per i beni elencati, descrivi gli scenari di minaccia plausibili; collega ogni scenario ai beni."},
        {"id": "valutazione", "titolo": "Valutazione dei rischi", "tipo": "valutazione", "prefisso": "R",
         "consegna": "Valuta ogni scenario con probabilità e impatto; collega ogni rischio allo scenario."},
        {"id": "trattamento", "titolo": "Trattamento", "tipo": "testo",
         "consegna": "Proponi le misure di trattamento per i rischi più alti, citando i documenti."}]}


_DEF_STATI = {"Conforme": "il requisito è soddisfatto e i documenti lo mostrano",
              "Parzialmente conforme": "il requisito è soddisfatto in parte, o i documenti lo mostrano solo in parte",
              "Non conforme": "i documenti mostrano che il requisito non è soddisfatto",
              "Non applicabile": "il requisito non riguarda il sistema in esame"}
# La base «senza matrice»: verifica di requisiti con stati chiusi, per le norme che non usano una matrice di rischio.
MODELLO_CONFORMITA = {
    "formato": FORMATO, "id": "", "nome": "", "versione": "", "standard": "", "tipo_valutazione": "conformita",
    "descrizione": "Verifica di conformità a requisiti, senza matrice di rischio.",
    "fattori": [], "assi": [], "livelli_rischio": [], "matrice": {}, "campi_extra": [], "sezioni_rapporto": [],
    "istruzioni_dominio": "Ogni verifica nomina il requisito che controlla. Se i documenti non dicono nulla su un "
                          "requisito, scrivilo come non documentato e scegli lo stato più prudente.",
    "esempio_guida": "",
    "fasi": [
        {"id": "ambito", "titolo": "Ambito e contesto", "tipo": "testo",
         "consegna": "Descrivi l'oggetto della verifica, i suoi confini e le parti coinvolte, citando i documenti."},
        {"id": "requisiti", "titolo": "Requisiti applicabili", "tipo": "elenco", "prefisso": "REQ",
         "consegna": "Elenca i requisiti della norma che si applicano al sistema, ognuno con il punto o l'articolo "
                     "da cui viene."},
        {"id": "verifica", "titolo": "Verifica di conformità", "tipo": "verifica", "prefisso": "V",
         "stati": [{"valore": k, "definizione": v} for k, v in _DEF_STATI.items()],
         "consegna": "Per ogni requisito indica lo stato di conformità, motivato con le frasi dei documenti; collega "
                     "ogni verifica al suo requisito."},
        {"id": "azioni", "titolo": "Azioni correttive", "tipo": "testo",
         "consegna": "Proponi le azioni per i requisiti non conformi o conformi in parte, dalla più urgente."}]}


def stati_predefiniti() -> list[dict]:
    return [{"valore": v, "definizione": _DEF_STATI[v]} for v in STATI_CONFORMITA]


def modelli_pronti() -> list[dict]:
    """Le basi della corsia «modello pronto»: le integrate, due matrici vuote (3×3 e 5×5) e la verifica di
    conformità senza matrice."""
    pronti = [{"id": d["id"], "nome": d["nome"], "definizione": copy.deepcopy(d)} for d in integrate().values()]
    return pronti + [{"id": "matrice_3x3", "nome": "Matrice 3×3 semplice", "definizione": copy.deepcopy(MODELLO_VUOTO)},
                     {"id": "matrice_5x5", "nome": "Matrice 5×5", "definizione": copy.deepcopy(MODELLO_5X5)},
                     {"id": "conformita", "nome": "Verifica di conformità (senza matrice)",
                      "definizione": copy.deepcopy(MODELLO_CONFORMITA)}]


def titoli_attesi(d: dict) -> list[str]:
    """Le parti che un documento di questa metodologia deve avere: le fasi, se ci sono, o le sei sezioni."""
    return [f["titolo"] for f in d.get("fasi") or []] or [s["titolo"] for s in d["sezioni_rapporto"]]


def voce(d: dict, personalizzata: bool) -> dict:
    return {"id": d["id"], "nome": d["nome"], "descrizione": d["descrizione"], "personalizzata": personalizzata,
            "definizione": copy.deepcopy(d)}


class Archivio:
    """Le integrate (sola lettura) e quelle dell'utente in <cartella_dati>/metodologie_rischio/.
    Ogni lettura rilegge i file: sono pochi e piccoli, e un file cambiato a mano vale subito."""

    def __init__(self, cartella_dati: Path):
        self.cartella = Path(cartella_dati) / SOTTOCARTELLA
        self._lock = threading.Lock()

    def _percorso(self, mid: str) -> Path:
        if not isinstance(mid, str) or not ID.fullmatch(mid):
            raise ErroreDefinizione("identificativo non valido: da 1 a 48 caratteri fra lettere minuscole, cifre, - e _")
        p = self.cartella / f"{mid}.json"
        if p.parent != self.cartella:            # difesa in più: l'espressione già esclude / e .
            raise ErroreDefinizione("identificativo non valido")
        return p

    def personalizzate(self) -> tuple[list[dict], list[dict]]:
        """(definizioni valide, problemi). Un file guasto, troppo grande, con un id diverso dal nome del
        file o che riusa un id riservato si salta e si dichiara; oltre il tetto non si legge altro."""
        voci, problemi = [], []
        if not self.cartella.is_dir():
            return voci, problemi
        for p in sorted(self.cartella.glob("*.json")):
            try:
                if len(voci) >= MAX_PERSONALIZZATE:
                    raise ErroreDefinizione(f"oltre il tetto di {MAX_PERSONALIZZATE} metodologie personalizzate")
                if p.stat().st_size > MAX_BYTE:
                    raise ErroreDefinizione(f"più di {MAX_BYTE // 1024} KB")
                try:
                    dati = json.loads(p.read_text(encoding="utf-8"))
                except (UnicodeDecodeError, ValueError) as e:
                    raise ErroreDefinizione(f"il file non è leggibile ({type(e).__name__})") from None
                d = valida(dati)
                if d["id"] != p.stem:
                    raise ErroreDefinizione(f"l'identificativo «{d['id']}» non coincide con il nome del file")
                if d["id"] in RISERVATI:
                    raise ErroreDefinizione("usa l'identificativo di una metodologia integrata")
                voci.append(d)
            except (ErroreDefinizione, OSError) as e:
                problemi.append({"file": p.name, "motivo": str(e)})
        return voci, problemi

    def elenco(self) -> dict:
        voci, problemi = self.personalizzate()
        return {"voci": [voce(d, False) for d in integrate().values()] + [voce(d, True) for d in voci],
                "problemi": problemi, "predefinita": PREDEFINITA, "modello_vuoto": copy.deepcopy(MODELLO_VUOTO),
                "modello_senza_matrice": copy.deepcopy(MODELLO_CONFORMITA),
                "modelli": [{"id": m["id"], "nome": m["nome"], "definizione": m["definizione"]} for m in modelli_pronti()],
                "limiti": {"byte": MAX_BYTE, "personalizzate": MAX_PERSONALIZZATE}}

    def scelte(self) -> list[dict]:
        voci, _ = self.personalizzate()
        return ([{"id": d["id"], "nome": d["nome"], "descrizione": d["descrizione"], "gruppo": "Integrate",
                  "esempio": d["esempio_guida"]} for d in integrate().values()]
                + [{"id": d["id"], "nome": d["nome"], "descrizione": d["descrizione"], "gruppo": "Personalizzate",
                    "esempio": d["esempio_guida"]} for d in voci])

    def leggi(self, mid: str) -> dict:
        mid = risolvi(mid or "")
        if mid in integrate():
            return copy.deepcopy(integrate()[mid])
        p = self._percorso(mid)
        voci, _ = self.personalizzate()
        d = next((x for x in voci if x["id"] == mid), None)
        if d is None:
            raise ErroreDefinizione(f"metodologia sconosciuta: {mid}" if not p.is_file()
                                    else f"la metodologia {mid} su disco non è valida", 404)
        return d

    def _controlla_modificabile(self, mid: str) -> Path:
        if mid in RISERVATI:
            raise ErroreDefinizione("le metodologie integrate non si modificano né si eliminano: duplicala come base", 403)
        return self._percorso(mid)

    def crea(self, dati) -> dict:
        d = valida(dati)
        p = self._controlla_modificabile(d["id"])
        with self._lock:
            if p.exists():
                raise ErroreDefinizione(f"esiste già una metodologia con identificativo «{d['id']}»", 409)
            if self.cartella.is_dir() and len(list(self.cartella.glob("*.json"))) >= MAX_PERSONALIZZATE:
                raise ErroreDefinizione(f"al massimo {MAX_PERSONALIZZATE} metodologie personalizzate: eliminane una", 409)
            _scrivi_atomico(p, serializza(d))
        return voce(d, True)

    def aggiorna(self, mid: str, dati) -> dict:
        p = self._controlla_modificabile(mid)
        if isinstance(dati, dict) and "id" not in dati:
            dati = dati | {"id": mid}
        d = valida(dati)
        if d["id"] != mid:
            raise ErroreDefinizione("l'identificativo non si cambia: crea una nuova metodologia")
        with self._lock:
            if not p.is_file():
                raise ErroreDefinizione(f"metodologia sconosciuta: {mid}", 404)
            _scrivi_atomico(p, serializza(d))
        return voce(d, True)

    def elimina(self, mid: str) -> None:
        p = self._controlla_modificabile(mid)
        with self._lock:
            if not p.is_file():
                raise ErroreDefinizione(f"metodologia sconosciuta: {mid}", 404)
            p.unlink()


def _scrivi_atomico(percorso: Path, testo: str) -> None:
    """File temporaneo nella stessa cartella e os.replace: un file letto a metà scrittura non esiste."""
    percorso.parent.mkdir(parents=True, exist_ok=True)
    tmp = percorso.with_name(f".{percorso.stem}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(testo, encoding="utf-8")
        os.replace(tmp, percorso)
    finally:
        tmp.unlink(missing_ok=True)
