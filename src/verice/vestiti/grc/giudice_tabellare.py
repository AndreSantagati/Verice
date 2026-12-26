"""
Giudice tabellare (Fase 7d): verdetti sulle affermazioni di una bozza senza usare il modello.

Una frase della bozza su un controllo («CT-014 ha una soglia di 90 giorni, verifica trimestrale») si confronta
con la riga giusta delle tabelle dei documenti, o con la frase che approva una deroga. Quattro verifiche:

- valore: soglia e frequenza contro il catalogo in vigore;
- stato: coppia controllo/asset contro il foglio degli stati;
- applicabilità: regola del controllo unita alla criticità dell'asset, poi le deroghe;
- deroga: deroga, asset e controllo nominati insieme in una sola unità dei documenti.

Un verdetto del giudice può togliere un rilievo del modello (vedi `RevisoreBozza._arbitra`), quindi nel dubbio il
giudice si astiene (`None`) e la frase passa ai livelli di sempre. Si astiene quando:

- il soggetto non è uno solo, o la sigla e il nome citati non sono dello stesso controllo;
- nella frase resta una parola che non sa leggere («entro», «almeno», «escalation»…);
- due fonti in vigore dicono cose diverse, o l'unica fonte è una tabella superata;
- la fonte è un estratto visivo.

Il ruolo di una tabella si legge dalle intestazioni e dal titolo, mai dalla posizione. Solo libreria standard.
"""
import re
from functools import lru_cache

from . import verifica_affermazioni as VA

# ---------- Ruoli delle colonne e delle tabelle ----------

_RE_COL_NOME = re.compile(r"\b(?:controll\w*|nome|denominazion\w*|descrizion\w*|requisit\w*|misur[ae]|asset|sistema|"
                          r"control|name|title|description)\b")
_RE_COL_VALORE = re.compile(r"\b(?:sogli[ae]|valor[ei]|limit[ei]|threshold|limit|value|retention)\b")
_RE_COL_FREQUENZA = re.compile(r"\b(?:frequenz\w*|periodicit\w*|cadenz\w*|frequency|periodicity)\b")
_RE_COL_APPLICABILITA = re.compile(r"\b(?:applicabilit\w*|perimetr\w*|scope|applicability|applies)\b")
_RE_COL_RESPONSABILE = re.compile(r"\b(?:responsabil\w*|owner|incaricat\w*|referent\w*)\b")
_RE_COL_CRITICITA = re.compile(r"\b(?:criticit\w*|criticality)\b")
_RE_COL_STATO = re.compile(r"\b(?:stat[oi]|status|attuazion\w*)\b")
_RE_SUPERATA = re.compile(r"\b(?:superat[aoie]|storic[aoi]|storico|obsolet[aoie]|abrogat[aoie]|sostituit[aoie]|"
                          r"archiviat[aoie]|superseded|obsolete|deprecated|withdrawn|history|historical)\b")
_RE_SIGLA_CELLA = re.compile(r"[A-Z]{2,6}[-_]\d{1,5}(?:[-_.][A-Za-z0-9]+)*")

# ---------- Lettura della frase ----------

# Parole che non cambiano il senso di una frase su valore, stato, applicabilità o deroga. Una parola fuori da
# questi elenchi fa astenere il giudice: per questo «entro», «almeno», «massimo», «ogni» e «circa» non ci sono.
_LEGAME = frozenset(
    "a ad al allo alla ai agli alle all da dal dallo dalla dai dagli dalle dall di del dello della dei degli delle dell "
    "in nel nello nella nei negli nelle nell su sul sullo sulla sui sugli sulle sull con per tra fra e ed o il lo la i "
    "gli le l un uno una che si è sono ha hanno viene vengono essere "
    "the of for to is are has have with and an in on by at its it as "
    "policy politica catalogo documento documenti documentazione controllo controlli requisito misura secondo "
    "previsto prevista previsti previste prevede stabilisce stabilito stabilita fissa fissato fissata definisce "
    "indica riporta richiede risulta pari control catalogue catalog document requires sets".split()
) | {"e"}
_PAROLE_VALORE = frozenset("soglia soglie valore valori limite approvata approvato vigente vigore verifica verifiche "
                           "frequenza periodicita cadenza revisione threshold value limit frequency review "
                           "approved".split())
_PAROLE_STATO = frozenset("asset sistema inventario stato attuale status system inventory currently".split())
_PAROLE_APPLICABILITA = frozenset("asset sistema applica applicano applicabile applicabilita resta fuori suo sua "
                                  "perimetro escluso esclusa ambito applies apply applicable scope outside "
                                  "inventario".split())
_PAROLE_DEROGA = frozenset("asset sistema deroga deroghe forza base virtu esentato esentata esente esonerato "
                           "esonerata esenzione exempt exempted waiver under".split())
_RE_PAROLA_SOGLIA = re.compile(r"\b(?:soglia|soglie|valore|valori|limite|threshold|limit|value)\b")
_RE_PAROLA_FREQUENZA = re.compile(r"\b(?:verifica|verifiche|frequenza|periodicita|cadenza|revisione|frequency|review)\b")
_RE_PAROLA_FREQUENZA_STRETTA = re.compile(r"\b(?:frequenza|periodicita|cadenza|frequency)\b")
_RE_PAROLA_AMBITO = re.compile(r"\b(?:applica|applicano|applicabil\w*|ambito|perimetro|riguard\w*|compres\w*|inclus\w*|estes\w*|estend\w*|"
                               r"appl(?:y|ies|icable)|scope|includ\w*)\b")
# Segni che `_norma` toglierebbe in silenzio: un confronto, una stima o una domanda non sono un valore affermato.
_RE_SEGNI = re.compile(r"[<>≤≥~≈±?]")
_RE_NEGAZIONE = re.compile(r"\b(?:non|nessun\w*|senza|mai|not|no|never|without)\b")

_STATO_SI = r"(?:implementat[oaie]|operativ[oaie]|attiv[oaie]|attuat[oaie]|implemented|operational|active)"
_RE_STATO_NO = re.compile(rf"\b(?:non|not)(?: \w+){{0,2}}? {_STATO_SI}\b(?: (?:e|ne|and|nor) {_STATO_SI}\b)?")
_RE_STATO_SI = re.compile(rf"\b{_STATO_SI}\b")
_RE_STATO_CORSO = re.compile(r"\b(?:in corso(?: di (?:implementazione|attuazione))?|in progress)\b")
_CELLE_STATO = {
    "si": frozenset(("implementato", "implementata", "operativo", "operativa", "attivo", "attiva", "attuato",
                     "attuata", "implemented", "operational", "active")),
    "no": frozenset(("non implementato", "non implementata", "non operativo", "non operativa", "non attivo",
                     "non attiva", "non attuato", "non attuata", "not implemented", "not operational", "inactive")),
    "in corso": frozenset(("in corso", "in corso di implementazione", "in corso di attuazione", "in progress")),
}

_RE_TUTTI = re.compile(r"\b(?:tutti (?:gli asset|i sistemi)|all (?:assets|systems))\b")
_RE_SENZA_ECCEZIONI = re.compile(r"\b(?:senza (?:alcuna )?eccezion[ei]|nessuna eccezione|without exceptions?)\b")
_RE_NON_SI_APPLICA = re.compile(r"\b(?:non (?:si applica(?:no)?|e applicabile)|does not apply|is not applicable)\b")
_RE_SI_APPLICA = re.compile(r"\b(?:si applica(?:no)?|e applicabile|applies|is applicable)\b")
_RE_INCLUSO = re.compile(r"\b(?:compres[oaie]|inclus[oaie]|including|included)\b")
_RE_REGOLA_CRITICITA = re.compile(r"(?:solo|soltanto|only) (?:(?:gli|i|agli|ai|per|to|for) )*(?:asset|assets|sistemi|"
                                  r"systems)?(?: (?:a|con|di|with|of))? ?(?:criticita|criticality)? ?"
                                  r"((?:alta|media|bassa|critica|high|medium|low|critical|e|o|and|or)"
                                  r"(?: (?:alta|media|bassa|critica|high|medium|low|critical|e|o|and|or))*)"
                                  r"(?: criticality)?(?: assets| systems)?")

_RE_ESENZIONE = re.compile(r"\b(?:esentat[oaie]|esent[ei]|esonerat[oaie]|esenzion[ei]|derog\w*|exempt\w*|waiver\w*)\b")
# Una deroga con queste parole può non valere: il giudice non la usa.
_RE_DEROGA_DUBBIA = re.compile(r"\b(?:revocat\w*|scadut\w*|respint\w*|rifiutat\w*|propost\w*|in attesa|richiest\w*|"
                               r"non|expired|revoked|rejected|proposed|pending|not)\b")
_RE_DATA_A_PAROLE = re.compile(r"\b(?:19|20)\d\d\b|\b(?:gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|"
                               r"settembre|ottobre|novembre|dicembre|january|february|march|april|june|july|august|"
                               r"september|october|november|december)\b")
# Parole larghe: dicono che un controllo o un asset può stare fuori dalla regola, senza dire come.
_RE_FUORI_REGOLA = re.compile(_RE_ESENZIONE.pattern + r"|\b(?:esclus\w*|esclud\w*|eccezion\w*|eccett\w*|dispens\w*|"
                              r"esoner\w*|exclu\w*|exception\w*|except)\b")
# Una frase dei documenti con queste parole può cambiare quello che la riga della tabella dice.
_RE_CAMBIA_LA_RIGA = re.compile(r"\b(?:sospes\w*|sospend\w*|abrogat\w*|ritirat\w*|dismess\w*|modificat\w*|"
                                r"aggiornat\w*|sostituit\w*|corrett\w*|errata|suspended|withdrawn|amended|replaced|"
                                r"eccezion\w*|eccett\w*|salvo|tranne|except\w*)\b")
_STATI_RIGA_IN_VIGORE = frozenset("attivo attiva in vigore vigente approvato approvata valido valida active approved "
                                  "in force".split()) | {"in vigore", "in force"}
_RE_REV = re.compile(r"\b(?:rev|revisione|revision|versione|version|v)\s*(\d+)\b")
_RE_SCADENZA = re.compile(r"\b(?:fino a\w*|scadenz\w*|scade|temporane\w*|temporal\w*|until|expir\w*|temporary)\b")
_RE_COMPENSATIVO = re.compile(r"\b(?:compensativ\w*|compensating)\b")


@lru_cache(maxsize=50_000)  # ogni affermazione rilegge la prosa dei documenti
def _norma(testo: str) -> str:
    return VA._normalizza_chiave_testo((testo or "").replace("’", "'").replace("‘", "'").replace("'", " "))


def _contiene(ago: str, pagliaio: str) -> bool:
    return bool(ago) and f" {ago} " in f" {pagliaio} "


def _senza(ago: str, testo: str) -> str:
    return " ".join(f" {testo} ".replace(f" {ago} ", "  ").split())


# ---------- Registro dei documenti ----------

def _colonna(intestazioni: list[str], regola: re.Pattern, esclusi: set[str]) -> str | None:
    """La colonna con quel ruolo, None se non c'è, '' se sono più d'una (ruolo ambiguo)."""
    trovate = [h for h in intestazioni if h not in esclusi and regola.search(_norma(h.replace("_", " ")))]
    return trovate[0] if len(trovate) == 1 else ("" if trovate else None)


def costruisci_registro(unita_b: list[dict]) -> dict:
    """Legge una volta le unità dei documenti (`VA.estrai_affermazioni`) e le ordina per ruolo."""
    gruppi: dict[tuple, list[dict]] = {}
    testi: list[dict] = []
    for u in unita_b or ():
        if u.get("da_verificare_visivo"):
            continue
        if u.get("attributi"):
            gruppi.setdefault((u.get("file"), u.get("id_blocco"), tuple(u["attributi"])), []).append(u)
        elif _norma(u["testo"]) != _norma(u.get("sezione") or ""):  # il titolo della sezione non è una frase
            testi.append(u)

    reg: dict = {"catalogo": {}, "storico": {}, "asset": {}, "stati": {}, "nomi_controllo": {}, "nomi_asset": {},
                 "blocchi_noti": set(),  # tabelle lette per ruolo: le loro righe non sono deroghe
                 "unita": list(testi)}
    # Fra tabelle con una revisione nel titolo vale solo la più alta: la più bassa resta come storico.
    revisioni = {k: int(m.group(1)) for k, righe in gruppi.items()
                 if (m := _RE_REV.search(_norma(righe[0].get("sezione") or "")))}
    ultima = max(revisioni.values(), default=0)
    for (file, bid, intest), righe in gruppi.items():
        vecchia = revisioni.get((file, bid, intest), ultima) < ultima
        intest = list(intest)
        superata = vecchia or bool(_RE_SUPERATA.search(_norma(" ".join([file or "", righe[0].get("sezione") or ""] + intest)
                                                   .replace("_", " "))))
        col_id = [h for h in intest if all(_RE_SIGLA_CELLA.fullmatch((r["attributi"][h] or "").strip()) for r in righe)]
        reg["unita"] += righe
        ruoli = {nome: _colonna(intest, regola, set(col_id)) for nome, regola in (
            ("valore", _RE_COL_VALORE), ("frequenza", _RE_COL_FREQUENZA), ("applicabilita", _RE_COL_APPLICABILITA),
            ("responsabile", _RE_COL_RESPONSABILE), ("criticita", _RE_COL_CRITICITA), ("stato", _RE_COL_STATO))}
        usate = set(col_id) | {c for c in ruoli.values() if c}
        ruoli["nome"] = _colonna(intest, _RE_COL_NOME, usate)
        if len(col_id) == 2 and ruoli["stato"]:
            reg["blocchi_noti"].add(bid)
            if not superata:
                for r in righe:
                    coppia = frozenset(r["attributi"][h].strip().upper() for h in col_id)
                    reg["stati"].setdefault(coppia, []).append((r, ruoli["stato"]))
            continue
        if len(col_id) != 1:
            continue
        e_asset = ruoli["criticita"] is not None and ruoli["valore"] is None
        e_catalogo = not e_asset and any(ruoli[x] is not None for x in ("valore", "frequenza", "applicabilita"))
        if not e_asset and not e_catalogo:
            continue
        reg["blocchi_noti"].add(bid)
        for r in righe:
            sigla = r["attributi"][col_id[0]].strip().upper()
            voce = {"unita": r, "ruoli": ruoli}
            if superata:
                if e_catalogo:
                    reg["storico"].setdefault(sigla, []).append(voce)
                continue
            reg["asset" if e_asset else "catalogo"].setdefault(sigla, []).append(voce)
            if ruoli["nome"] and (nome := _norma(r["attributi"][ruoli["nome"]])):
                if len(nome) >= 3:
                    reg["nomi_asset" if e_asset else "nomi_controllo"].setdefault(nome, set()).add(sigla)
    return reg


# ---------- Soggetti di un testo ----------

def _per_nome(norma: str, nomi: dict[str, set[str]]) -> tuple[set[str], list[str]]:
    """Le sigle dei nomi presenti nel testo. Un nome contenuto in un altro più lungo già trovato non conta."""
    trovati: list[str] = []
    resto = norma
    for nome in sorted((n for n in nomi if _contiene(n, norma)), key=len, reverse=True):
        if _contiene(nome, resto):
            trovati.append(nome)
            resto = _senza(nome, resto)
    return {s for n in trovati for s in nomi[n]}, trovati


def soggetti(testo: str, reg: dict) -> dict:
    """Controlli, asset e altre sigle nominati in `testo`, per sigla o per nome esatto."""
    norma = _norma(testo)
    sigle = {m.group(1).upper() for m in VA._RE_SIGLA.finditer(testo or "")}
    nc, nomi_c = _per_nome(norma, reg["nomi_controllo"])
    na, nomi_a = _per_nome(norma, reg["nomi_asset"])
    sc = {s for s in sigle if s in reg["catalogo"] or s in reg["storico"]}
    sa = {s for s in sigle if s in reg["asset"]}
    return {
        "controlli": sc | nc, "asset": sa | na, "altre": sigle - sc - sa,
        # La sigla e il nome citati insieme devono essere della stessa voce.
        "coerenti": (not sc or not nc or sc == nc) and (not sa or not na or sa == na),
        "nomi": nomi_c + nomi_a,
    }


def _residuo(testo: str, sogg: dict, valori: list[dict]) -> str:
    """La frase normalizzata senza sigle, valori e nomi già riconosciuti."""
    t = VA._RE_SIGLA.sub(" ", testo)
    for v in valori:
        t = t.replace(v["raw"], " ", 1)
    t = _norma(t)
    for nome in sogg["nomi"]:
        t = _senza(nome, t)
    return t


def _parole_note(residuo: str, *elenchi: frozenset) -> bool:
    noti = _LEGAME.union(*elenchi)
    return all(p in noti for p in residuo.split())


# ---------- Verdetto ----------

def _verdetto(esito: str, verifica: str, u: dict, sogg: dict, motivazione: str, affermato: str, fonte: str,
              verificati: list[str], non_citati: list[str]) -> dict:
    return {
        "esito": esito,
        "metodo": "python",
        "confidenza": "deterministica",
        "id_fonte": u["id_blocco"],
        "file_fonte": u["file"],
        "riga_fonte": u.get("riga_originale") or u["testo"],
        "valore_affermato": affermato,
        "valore_fonte": fonte,
        "motivazione": motivazione,
        "da_verificare_visivo": False,
        "tracce": [],
        "giudice": {
            "verifica": verifica,
            "controlli": sorted(sogg["controlli"]),
            "asset": sorted(sogg["asset"]),
            "attributi_verificati": verificati,
            "attributi_non_citati": non_citati,
        },
    }


def _riga_unica(voci: list[dict] | None) -> dict | None:
    return voci[0] if voci and len(voci) == 1 else None


def _cella(voce: dict, ruolo: str) -> str:
    col = voce["ruoli"].get(ruolo)
    return (voce["unita"]["attributi"].get(col) or "").strip() if col else ""


def _riga_sicura(voce: dict) -> bool:
    """La riga vale così com'è: nessuna nota con eccezioni, nessuno stato diverso da «in vigore»."""
    stato = _norma(_cella(voce, "stato").replace("_", " "))
    if voce["ruoli"].get("stato") == "" or (stato and stato not in _STATI_RIGA_IN_VIGORE):
        return False
    note = [v for h, v in voce["unita"]["attributi"].items() if h not in set(voce["ruoli"].values())]
    return not any(_RE_FUORI_REGOLA.search(n) or _RE_CAMBIA_LA_RIGA.search(n) for n in map(_norma, note))


def _prosa_su(ct: str, asset: str | None, reg: dict):
    """Le frasi in vigore dei documenti che nominano il controllo, o solo l'asset senza nessun controllo."""
    nomi = [n for n, s in reg["nomi_controllo"].items() if ct in s]
    nomi_asset = [n for n, s in reg["nomi_asset"].items() if asset in s] if asset else []
    for u in reg["unita"]:
        if u.get("attributi") or _RE_SUPERATA.search(_norma(u.get("sezione") or "")):
            continue
        n, sigle = _norma(u["testo"]), u.get("sigle") or ()
        su_ct = ct in sigle or any(_contiene(x, n) for x in nomi)
        su_asset = bool(asset) and (asset in sigle or any(_contiene(x, n) for x in nomi_asset))
        if su_ct or (su_asset and not soggetti(u["testo"], reg)["controlli"]):
            for nome in sorted(nomi + nomi_asset, key=len, reverse=True):
                n = _senza(nome, n)  # «server applicativi» nel nome non parla di applicabilità
            yield u, n, su_ct, su_asset


def _prosa_discorde(ct: str, valore: dict | None, periodi: set[str], reg: dict) -> bool:
    """La prosa in vigore tocca la soglia o la frequenza di quel controllo senza ripetere quello che dice la riga.
    Non serve capire che cosa cambia («scende a 60», «ridotta della metà»): basta che non sia una conferma."""
    for u, n, su_ct, _ in _prosa_su(ct, None, reg):
        if not su_ct or _RE_ESENZIONE.search(n):
            continue  # una deroga toglie l'obbligo a un asset, non cambia la soglia; con un valore si vede sotto
        if _RE_CAMBIA_LA_RIGA.search(n) or _RE_NEGAZIONE.search(n):
            return True
        altri = VA.periodicita_nel_testo(n)
        if periodi and altri != periodi and (altri or _RE_PAROLA_FREQUENZA_STRETTA.search(n)):
            return True
        valori = VA.estrai_valori_tipizzati(u["testo"])
        if valore and (any(v["chiave_cmp"] != valore["chiave_cmp"] for v in valori)
                       or (not valori and _RE_PAROLA_SOGLIA.search(n))):
            return True
    return any(_RE_ESENZIONE.search(n) and VA.estrai_valori_tipizzati(u["testo"]) for u, n, su_ct, _ in
               _prosa_su(ct, None, reg) if su_ct)


def _giudica_valore(testo: str, sogg: dict, reg: dict) -> dict | None:
    ct = next(iter(sogg["controlli"]))
    voce = _riga_unica(reg["catalogo"].get(ct))
    if voce is None or sogg["asset"] or sogg["altre"] or not _riga_sicura(voce):
        return None
    valori = VA.estrai_valori_tipizzati(testo)
    residuo = _residuo(testo, sogg, valori)
    periodi = VA.periodicita_nel_testo(residuo)
    residuo = VA.senza_periodicita(residuo)
    if len(valori) > 1 or len(periodi) > 1 or not (valori or periodi) or _RE_NEGAZIONE.search(residuo) \
            or not _parole_note(residuo, _PAROLE_VALORE) \
            or (valori and not _RE_PAROLA_SOGLIA.search(residuo)) \
            or (periodi and not _RE_PAROLA_FREQUENZA.search(residuo)):
        return None

    confronti: list[tuple[str, str, str, str]] = []  # (attributo, affermato, fonte, esito)
    if valori:
        cella = _cella(voce, "valore")
        tipi = VA.estrai_valori_tipizzati(cella)
        # La cella deve contenere solo il valore: «90 giorni (30 per gli amministratori)» non decide.
        if len(tipi) != 1 or _RE_SEGNI.search(cella) or _norma(cella.replace(tipi[0]["raw"], " ", 1)) \
                or _prosa_discorde(ct, tipi[0], set(), reg):
            return None
        confronti.append(("soglia", valori[0]["raw"], cella, VA._confronta_valori_rigoroso(valori[0]["raw"], cella)))
    if periodi:
        cella = _cella(voce, "frequenza")
        fonte = VA.periodicita_nel_testo(_norma(cella))
        if len(fonte) != 1 or VA.senza_periodicita(_norma(cella)) or _prosa_discorde(ct, None, fonte, reg):
            return None
        confronti.append(("frequenza", next(iter(periodi)), cella, "uguali" if fonte == periodi else "diversi"))
    diversi = [c for c in confronti if c[3] == "diversi"]
    u = voce["unita"]
    if diversi:
        attributo, affermato, fonte, _ = diversi[0]
        vecchio = attributo == "soglia" and any(
            VA._confronta_valori_rigoroso(affermato, _cella(s, "valore")) == "uguali"
            for s in reg["storico"].get(ct, ()))
        return _verdetto("contraddetta", "valore", u, sogg,
                         f"{ct}, {attributo}: la bozza afferma '{affermato}', la riga in vigore riporta '{fonte}'"
                         + (" (il valore della bozza è quello di una revisione superata)." if vecchio else "."),
                         affermato, fonte, [c[0] for c in confronti], [])
    if any(c[3] != "uguali" for c in confronti):
        return None
    citati = {c[0] for c in confronti}
    non_citati = [r for r in ("applicabilita", "responsabile") if _cella(voce, r)]
    non_citati += [n for n, r in (("soglia", "valore"), ("frequenza", "frequenza")) if n not in citati and _cella(voce, r)]
    return _verdetto("supportata", "valore", u, sogg,
                     f"{ct}: " + ", ".join(f"{a} '{x}' coincide con '{y}'" for a, x, y, _ in confronti) + ".",
                     confronti[0][1], confronti[0][2], sorted(citati), non_citati)


def _giudica_stato(testo: str, sogg: dict, reg: dict) -> dict | None:
    ct, asset = next(iter(sogg["controlli"])), next(iter(sogg["asset"]))
    righe = reg["stati"].get(frozenset((ct, asset))) or []
    if len(righe) != 1 or sogg["altre"] or VA.estrai_valori_tipizzati(testo):
        return None
    residuo = _residuo(testo, sogg, [])
    classi = set()
    for classe, regola in (("in corso", _RE_STATO_CORSO), ("no", _RE_STATO_NO), ("si", _RE_STATO_SI)):
        if regola.search(residuo):
            classi.add(classe)
            residuo = " ".join(regola.sub(" ", residuo).split())
    if len(classi) != 1 or _RE_NEGAZIONE.search(residuo) or not _parole_note(residuo, _PAROLE_STATO):
        return None
    u, col = righe[0]
    note = [_norma(v) for h, v in u["attributi"].items() if h != col]
    # Una frase che parla di quel controllo su quell'asset può aggiornare il foglio («è stato disattivato»).
    if any(_RE_FUORI_REGOLA.search(n) or _RE_CAMBIA_LA_RIGA.search(n) for n in note) \
            or any(su_ct and su_asset for _, _, su_ct, su_asset in _prosa_su(ct, asset, reg)):
        return None
    cella = u["attributi"][col].strip()
    fonte = next((c for c, forme in _CELLE_STATO.items() if _norma(cella.replace("_", " ")) in forme), None)
    if fonte is None:
        return None
    affermato = next(iter(classi))
    esito = "supportata" if fonte == affermato else "contraddetta"
    parole = {"si": "implementato", "no": "non implementato", "in corso": "in corso"}[affermato]
    return _verdetto(esito, "stato", u, sogg, f"{ct} su {asset}: la bozza afferma «{parole}», l'inventario riporta "
                                              f"'{cella}'.", parole, cella, ["stato"], [])


def _deroghe(ct: str, reg: dict) -> list[tuple[dict, dict, bool]]:
    """Le unità in vigore che parlano di una deroga su `ct`: (unità, soggetti, sicura)."""
    out = []
    for u in reg["unita"]:
        n = _norma(u["testo"])
        if u["id_blocco"] in reg["blocchi_noti"] or not _RE_FUORI_REGOLA.search(n + " " + _norma(u.get("sezione") or "")):
            continue
        s = soggetti(u["testo"], reg)
        # Un'esclusione che non nomina nessun controllo conosciuto può riguardare anche questo.
        if s["controlli"] and ct not in s["controlli"]:
            continue
        sicura = (len(s["controlli"]) == 1 and len(s["asset"]) == 1 and s["coerenti"] and len(s["altre"]) <= 1
                  and bool(_RE_ESENZIONE.search(n)) and not _RE_DEROGA_DUBBIA.search(n)
                  and not any(v["tipo"] == "data" for v in VA.estrai_valori_tipizzati(u["testo"]))
                  and not _RE_DATA_A_PAROLE.search(n)
                  and not _RE_SUPERATA.search(_norma(u.get("sezione") or "")))
        out.append((u, s, sicura))
    return out


def _criticita_ammesse(regola: str) -> set[str] | None:
    """Le criticità a cui si applica un controllo; insieme vuoto = tutti gli asset; None = regola non letta."""
    r = _norma(regola)
    if _RE_TUTTI.fullmatch(r) or r in ("tutti", "all"):
        return set()
    m = _RE_REGOLA_CRITICITA.fullmatch(r)
    return ({p for p in m.group(1).split() if p not in ("e", "o", "and", "or")} or None) if m else None


def _giudica_applicabilita(testo: str, sogg: dict, reg: dict) -> dict | None:
    ct = next(iter(sogg["controlli"]))
    voce = _riga_unica(reg["catalogo"].get(ct))
    if voce is None or sogg["altre"] or VA.estrai_valori_tipizzati(testo) or not _riga_sicura(voce):
        return None
    ammesse = _criticita_ammesse(_cella(voce, "applicabilita"))
    deroghe = _deroghe(ct, reg)
    if ammesse is None or not all(sicura for _, _, sicura in deroghe):
        return None
    note_deroga = {id(u) for u, _, _ in deroghe}
    if any(id(u) not in note_deroga and (_RE_PAROLA_AMBITO.search(n) or _RE_NEGAZIONE.search(n)
                                         or _RE_CAMBIA_LA_RIGA.search(n))
           for u, n, _, _ in _prosa_su(ct, next(iter(sogg["asset"]), None), reg)):
        return None
    residuo = _residuo(testo, sogg, [])
    tutti, senza_ecc = bool(_RE_TUTTI.search(residuo)), bool(_RE_SENZA_ECCEZIONI.search(residuo))
    negata = bool(_RE_NON_SI_APPLICA.search(residuo))
    if not negata and not _RE_SI_APPLICA.search(residuo):
        return None
    for regola in (_RE_TUTTI, _RE_SENZA_ECCEZIONI, _RE_NON_SI_APPLICA, _RE_SI_APPLICA, _RE_INCLUSO):
        residuo = " ".join(regola.sub(" ", residuo).split())
    if _RE_NEGAZIONE.search(residuo) or not _parole_note(residuo, _PAROLE_APPLICABILITA) or (negata and tutti):
        return None

    u, regola = voce["unita"], _cella(voce, "applicabilita")
    asset = next(iter(sogg["asset"]), None)
    in_ambito = None
    if asset is not None:
        riga = _riga_unica(reg["asset"].get(asset))
        criticita = _norma(_cella(riga, "criticita")) if riga else ""
        if ammesse and not criticita:
            return None
        in_ambito = not ammesse or criticita in ammesse
    derogata = next((d for d, s, _ in deroghe if asset is not None and asset in s["asset"]), None)

    def _v(esito: str, fonte_u: dict, motivo: str, affermato: str, fonte: str) -> dict:
        return _verdetto(esito, "applicabilita", fonte_u, sogg, motivo, affermato, fonte, ["applicabilita"], [])

    if tutti:
        if ammesse:
            return _v("contraddetta", u, f"{ct}: la bozza lo applica a tutti gli asset, la riga in vigore riporta "
                                         f"'{regola}'.", "tutti gli asset", regola)
        if derogata or (deroghe and senza_ecc):
            d = derogata or deroghe[0][0]
            return _v("contraddetta", d, f"{ct}: la bozza lo applica a tutti gli asset, ma i documenti approvano una "
                                         "deroga.", "tutti gli asset", d["testo"])
        return None if deroghe else _v("supportata", u, f"{ct}: applicabilità '{regola}', nessuna deroga nei "
                                                        "documenti.", "tutti gli asset", regola)
    if asset is None or senza_ecc:
        return None
    if negata:
        if derogata is not None:
            return None  # esentato e «fuori dal perimetro» non sono la stessa cosa: decide chi legge
        return _v("contraddetta" if in_ambito else "supportata", u,
                  f"{ct}: applicabilità '{regola}', {asset} {'rientra' if in_ambito else 'non rientra'} nell'ambito.",
                  f"non si applica a {asset}", regola)
    if derogata is not None:
        return _v("contraddetta", derogata, f"{ct}: {asset} ha una deroga approvata.", f"si applica a {asset}",
                  derogata["testo"])
    return _v("supportata" if in_ambito else "contraddetta", u,
              f"{ct}: applicabilità '{regola}', {asset} {'rientra' if in_ambito else 'non rientra'} nell'ambito.",
              f"si applica a {asset}", regola)


def _giudica_deroga(testo: str, sogg: dict, reg: dict) -> dict | None:
    ct, asset = next(iter(sogg["controlli"])), next(iter(sogg["asset"]))
    residuo = _residuo(testo, sogg, [])
    if len(sogg["altre"]) > 1 or VA.estrai_valori_tipizzati(testo) or _RE_NEGAZIONE.search(residuo) \
            or not _parole_note(residuo, _PAROLE_DEROGA):
        return None
    sigla = next(iter(sogg["altre"]), None)
    # Ogni altra frase su questo controllo e questo asset può cambiare la deroga («è scaduta»).
    trovate = [(u, s, sicura) for u, s, sicura in _deroghe(ct, reg) if asset in s["asset"]]
    if len(trovate) != 1 or not trovate[0][2]:
        return None
    u, s, _ = trovate[0]
    if reg["stati"].get(frozenset((ct, asset))):
        return None  # esentato ma con uno stato nell'inventario: può essere un'incoerenza vera
    if sigla is not None and s["altre"] != {sigla}:
        return None  # la deroga esiste ma con un'altra sigla: lo valuta il modello
    n, mia = _norma(u["testo"]), _norma(testo)
    non_citati = [nome for nome, regola in (("scadenza", _RE_SCADENZA), ("controllo_compensativo", _RE_COMPENSATIVO))
                  if regola.search(n) and not regola.search(mia)]
    return _verdetto("supportata", "deroga", u, sogg, f"{ct}: la deroga{' ' + sigla if sigla else ''} per {asset} è nei "
                                                      "documenti.", f"{asset} esentato da {ct}", u["testo"],
                     ["deroga"], non_citati)


def giudica(aff: dict, reg: dict) -> dict | None:
    """Il verdetto su una affermazione, o None se il giudice non è sicuro."""
    testo = aff.get("testo") or ""
    if aff.get("da_verificare_visivo") or not testo.strip() or _RE_SEGNI.search(testo):
        return None
    sogg = soggetti(testo, reg)
    if len(sogg["controlli"]) != 1 or len(sogg["asset"]) > 1 or not sogg["coerenti"]:
        return None
    n = _norma(testo)
    if sogg["asset"] and _RE_ESENZIONE.search(n):
        return _giudica_deroga(testo, sogg, reg)
    if _RE_SI_APPLICA.search(n) or _RE_NON_SI_APPLICA.search(n):
        return _giudica_applicabilita(testo, sogg, reg)
    if sogg["asset"]:
        return _giudica_stato(testo, sogg, reg)
    return _giudica_valore(testo, sogg, reg)


# ---------- Arbitrato sui rilievi del modello ----------

_RE_OMISSIONE = re.compile(
    r"\b(?:non (?:lo |la |li |le |ne |vi |si |viene |vengono |e |sono )?(?:cita\w*|menziona\w*|specifica\w*|indica\w*|"
    r"riporta\w*|precisa\w*|include\w*|inclus\w*|dichiara\w*|esplicita\w*|fa riferimento|accenna\w*)|omett\w*|"
    r"omission\w*|omess\w*|senza (?:specificare|citare|indicare|menzionare|precisare|riportare)|manca\w*|tralascia\w*)\b")
_RE_LIMITE = re.compile(r"\b(?:solo|soltanto|esclusivamente|limitat\w*|limitazion\w*|restri\w*|condizion\w*|vincol\w*|"
                        r"ignora\w*)\b")
_ATTRIBUTI_OMESSI = (
    ("scadenza", re.compile(_RE_SCADENZA.pattern + r"|\b(?:condizion\w*|migrazion\w*|durata|termine)\b")),
    ("controllo_compensativo", _RE_COMPENSATIVO),
    ("applicabilita", re.compile(r"\b(?:applicabilit\w*|criticit\w*|perimetr\w*|ambito)\b")),
    ("responsabile", re.compile(r"\b(?:responsabil\w*|team|assegnat\w*|owner)\b")),
)
_DECLASSATO = {"scadenza": "lacuna", "controllo_compensativo": "lacuna", "applicabilita": "miglioramento",
               "responsabile": "miglioramento"}
_RE_ALTRA_PARTE = re.compile(r"\b(?:altrove|altr[ae] (?:sezion\w*|part\w*)|stessa bozza|ripetut\w*|duplicat\w*)\b")


def arbitra_rilievo(problema: str, correzione: str, affermazioni: list[dict], reg: dict) -> dict | None:
    """Che cosa fare di un rilievo «errore»: None (resta), oppure {"azione", "tipo", "affermazioni"}.

    `affermazioni`: tutte le frasi della sezione, anche quelle descrittive che nessuno ha verificato. Si interviene
    solo se il rilievo nomina almeno una frase, tutte le frasi che nomina sono confermate dal giudice e coprono ogni
    controllo e asset del rilievo. Un verdetto del modello non basta mai."""
    sogg = soggetti(problema, reg)
    if not sogg["controlli"] and not sogg["asset"]:
        sogg = soggetti(correzione, reg)
    chiave = "controlli" if sogg["controlli"] else "asset"
    if not sogg[chiave]:
        return None
    nominate = [a for a in affermazioni if soggetti(a["testo"], reg)[chiave] & sogg[chiave]]
    if not nominate or not all(a.get("giudice") and a.get("esito") == "supportata" for a in nominate):
        return None
    note = {m.group(1).upper() for a in nominate for x in (a["testo"], a["riga_fonte"]) for m in VA._RE_SIGLA.finditer(x)}
    if sogg["altre"] - note or any(sogg[k] - {x for a in nominate for x in a["giudice"][k]}
                                   for k in ("controlli", "asset")):
        return None
    n = _norma(problema)
    if _RE_ALTRA_PARTE.search(n):
        return None
    omessi = {x for a in nominate for x in a["giudice"]["attributi_non_citati"]}
    for attributo, regola in _ATTRIBUTI_OMESSI:
        if attributo in omessi and regola.search(n):
            # Scadenza e controllo compensativo: la bozza non li cita, quindi un rilievo che ne parla segnala proprio
            # quello («la deroga vale solo fino alla migrazione»). Gli altri compaiono anche come contorno.
            if attributo in ("scadenza", "controllo_compensativo") or _RE_OMISSIONE.search(n) \
                    or (attributo == "applicabilita" and _RE_LIMITE.search(n)):
                return {"azione": "declassa", "tipo": _DECLASSATO[attributo], "affermazioni": nominate}
    return {"azione": "ritira", "tipo": "", "affermazioni": nominate}
