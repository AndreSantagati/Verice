"""
Verice R3 — Nucleo neuro-simbolico per documenti e GRC:
1. Risolutore simbolico deterministico di vincoli comparativi e unità (`entro`, `almeno`,
   `massimo`, `<=`, `>=`, conversione durate ore/giorni/settimane/mesi/anni) per coprire i
   casi in cui `giudice_tabellare` si astiene;
2. Verificatore deterministico di identificativi / omoglifi (stile Tableaux Verification,
   arXiv:2605.26942: es. `BF-1HTJ0` vs `BF-1HTJO`, `0`/`O`, `1`/`I`/`l`);
3. Micro-verifica LLM con Draft-Conditioned Constrained Decoding (`motori.chat_dccd`,
   «Reason Free, Constrain Late», arXiv:2603.03305 / arXiv:2605.26128), biforcata per fascia
   hardware (`hardware.regime_esecuzione`);
4. Falsificatore avversariale a contesto pulito vincolato a citazione letterale verificata in
   Python: un rilievo LLM può essere ritirato/declassato solo con uno span letterale reale
   estratto dalle evidenze, azzerando ritiri allucinati.

Solo libreria standard + moduli interni Verice.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from ... import hardware, motori
from . import giudice_tabellare as GT
from . import verifica_affermazioni as VA

# ---------- 1. Risolutore simbolico di vincoli comparativi e unità ----------

# Durate esatte convertibili in secondi (nessuna conversione approssimata mesi/anni <-> giorni).
_UNITA_DURATA_ESATTA: dict[str, Decimal] = {
    "s": Decimal(1), "sec": Decimal(1), "secondo": Decimal(1), "secondi": Decimal(1),
    "second": Decimal(1), "seconds": Decimal(1),
    "min": Decimal(60), "minuto": Decimal(60), "minuti": Decimal(60),
    "minute": Decimal(60), "minutes": Decimal(60),
    "h": Decimal(3600), "ora": Decimal(3600), "ore": Decimal(3600),
    "hour": Decimal(3600), "hours": Decimal(3600),
    "g": Decimal(86400), "gg": Decimal(86400), "giorno": Decimal(86400), "giorni": Decimal(86400),
    "day": Decimal(86400), "days": Decimal(86400),
    "settimana": Decimal(604800), "settimane": Decimal(604800),
    "week": Decimal(604800), "weeks": Decimal(604800),
}

# Durate di calendario esatte in mesi: 1 anno == 12 mesi (esatto).
_UNITA_DURATA_MESI: dict[str, Decimal] = {
    "mese": Decimal(1), "mesi": Decimal(1), "month": Decimal(1), "months": Decimal(1),
    "anno": Decimal(12), "anni": Decimal(12), "year": Decimal(12), "years": Decimal(12),
}

_UNITA_CONTEGGIO = {
    "caratteri": "caratteri", "carattere": "caratteri", "chars": "caratteri", "characters": "caratteri",
    "bit": "bit", "bits": "bit", "byte": "byte", "bytes": "byte",
    "tentativi": "tentativi", "tentativo": "tentativi", "attempts": "tentativi",
    "fattori": "fattori", "fattore": "fattori", "factors": "fattori",
    "%": "percentuale", "percento": "percentuale",
}

_RE_OP_VAL = re.compile(
    r"(?P<op>(?:entro(?:\s+e\s+non\s+oltre)?|al\s+massimo|massimo|non\s+oltre|fino\s+a|almeno|minimo|"
    r"non\s+meno\s+di|meno\s+di|inferiore\s+a|sotto|pi[uù]\s+di|superiore\s+a|oltre|"
    r"at\s+most|no\s+more\s+than|within|up\s+to|at\s+least|minimum|less\s+than|more\s+than|"
    r"<=|>=|≤|≥|<|>)\s*)?"
    r"(?P<num>\d+(?:[.,]\d+)?)\s*"
    r"(?P<pref_tipo>(?:working|business|calendar)\s+)?"
    r"(?P<unita>%|percento|second[oi]|seconds?|sec|minut[oi]|minutes?|min|or[ae]|hours?|"
    r"workdays?|giorn[oi]|days?|gg|settiman[ae]|weeks?|mes[ei]|months?|ann[oi]|years?|"
    r"caratter[ei]|characters?|chars|bits?|bytes?|tentativ[oi]|attempts?|fattor[ei]|factors?|[hgs])"
    r"(?P<suff_tipo>\s+(?:lavorativ[oi]|ferial[ei]|util[ei]|di\s+calendario|solari?|natural[ei]))?(?![a-z])",
    re.I,
)

# Negazioni o eccezioni residue (valutate DOPO aver rimosso il vincolo con eventuali «non oltre»/«non meno di»).
_RE_NEGAZIONE_RESIDUA = re.compile(
    r"\b(?:non|nessun\w*|senza|mai|neppure|nemmeno|neanche|not|no|never|without|"
    r"esclus\w*|eccett\w*|salvo|tranne|except\w*|unless|fuorch[eé]|derog\w*)\b",
    re.I,
)
_RE_LAVORATIVI_TESTO = re.compile(r"\b(?:lavorativ[oi]|ferial[ei]|working\s+days?|business\s+days?|workdays?)\b", re.I)

# Assi di soggetti/qualificatori mutualmente incompatibili: se bozza e fonte cadono su classi diverse → astensione.
_ASSI_SOGGETTO = (
    ("ruolo", (
        ("admin", re.compile(r"\b(?:amministrator\w*|admin\w*|privilegiat\w*|privileged|root|superuser)\b", re.I)),
        ("utente", re.compile(r"\b(?:utent\w*|dipendent\w*|standard|ordinar\w*|users?|employees?)\b", re.I)),
        ("esterno", re.compile(r"\b(?:estern\w*|fornitor\w*|terz[ie]|third[- ]part\w*|vendors?|contractors?)\b", re.I)),
    )),
    ("cadenza_soggetto", (
        ("giornaliero", re.compile(r"\b(?:giornalier\w*|quotidian\w*|daily)\b", re.I)),
        ("settimanale", re.compile(r"\b(?:settimanal\w*|weekly)\b", re.I)),
        ("mensile", re.compile(r"\b(?:mensil\w*|monthly)\b", re.I)),
        ("trimestrale", re.compile(r"\b(?:trimestral\w*|quarterly)\b", re.I)),
        ("annuale", re.compile(r"\b(?:annual\w*|yearly)\b", re.I)),
    )),
    ("criticita", (
        ("critico", re.compile(r"\b(?:critic\w*|alta\s+criticit\w*|tier[- ]?1|high[- ]?criticality)\b", re.I)),
        ("medio", re.compile(r"\b(?:media\s+criticit\w*|tier[- ]?2|medium[- ]?criticality)\b", re.I)),
        ("basso", re.compile(r"\b(?:bassa\s+criticit\w*|non[- ]?critic\w*|tier[- ]?3|low[- ]?criticality)\b", re.I)),
    )),
    ("ambito_oggetto", (
        ("backup", re.compile(r"\b(?:backup\w*|copi[ae]\s+di\s+sicurezza)\b", re.I)),
        ("log", re.compile(r"\b(?:log\w*|audit\s+trail|registri\s+di\s+accesso)\b", re.I)),
        ("notifica", re.compile(r"\b(?:notific\w*|segnalazion\w*|comunicazion\w*|reporting)\b", re.I)),
        ("ripristino", re.compile(r"\b(?:ripristin\w*|recovery|rto|rpo)\b", re.I)),
        ("password", re.compile(r"\b(?:password\w*|passphrase\w*|credenzial\w*)\b", re.I)),
        ("patch", re.compile(r"\b(?:patch\w*|aggiornament\w*\s+di\s+sicurezza|remediation)\b", re.I)),
        ("sessione", re.compile(r"\b(?:session\w*|timeout\s+inattivit\w*|blocco\s+schermo)\b", re.I)),
        ("chiavi", re.compile(r"\b(?:chiav\w*|certificat\w*|rotazione\s+chiav\w*|keys?)\b", re.I)),
    )),
)

_STOP_SOGGETTO = frozenset(
    "che con dal dallo dalla dai dagli dalle del dello della dei degli delle nel nello nella nei negli nelle "
    "sul sullo sulla sui sugli sulle per tra fra gli una uno sono essere viene vengono hanno deve devono "
    "prevede previsto prevista previsti previste richiede richiesto richiesta richiesti richieste impone "
    "fissa fissato fissata stabilisce stabilito stabilita indica riporta definisce risulta pari valore "
    "soglia limite policy politica controllo controlli requisito misura documento documenti bozza fonte "
    "the and for with from that this are has have must requires required sets set limit threshold value "
    "policy control requirement document standard vigente vigore approvato approvata".split()
)


def _normalizza_operatore(op_grezzo: str | None) -> str:
    t = " ".join((op_grezzo or "").lower().split())
    if not t:
        return "=="
    if t in ("<=", "≤", "entro", "entro e non oltre", "al massimo", "massimo", "non oltre",
             "fino a", "at most", "no more than", "within", "up to"):
        return "<="
    if t in (">=", "≥", "almeno", "minimo", "non meno di", "at least", "minimum"):
        return ">="
    if t in ("<", "meno di", "inferiore a", "sotto", "less than"):
        return "<"
    if t in (">", "più di", "piu di", "superiore a", "oltre", "more than"):
        return ">"
    return "=="


def estrai_vincolo_numerico(testo: str) -> list[dict]:
    """Estrae vincoli `(op, valore, dimensione, raw)` da una frase o cella di policy.

    Distingue rigorosamente:
    - `durata_lavorativa_g`: giorni lavorativi/feriali/business/working days (mai equiparati a solari);
    - `durata_mesi`: mesi e anni di calendario (`1 anno == 12 mesi` esatto);
    - `durata_s`: secondi, minuti, ore, giorni di calendario/solari, settimane."""
    out = []
    for m in _RE_OP_VAL.finditer(testo or ""):
        unita_raw = (m.group("unita") or "").lower().strip()
        pref = " ".join((m.group("pref_tipo") or "").lower().split())
        suff = " ".join((m.group("suff_tipo") or "").lower().split())
        num_s = m.group("num").replace(",", ".")
        try:
            num = Decimal(num_s)
        except InvalidOperation:
            continue

        e_lavorativo = (
            unita_raw in ("workday", "workdays")
            or pref in ("working", "business")
            or any(suff.startswith(k) for k in ("lavorativ", "ferial", "util"))
        )
        if e_lavorativo:
            if unita_raw not in ("workday", "workdays", "giorno", "giorni", "day", "days", "gg", "g"):
                continue
            dim, val = "durata_lavorativa_g", num
        elif unita_raw in _UNITA_DURATA_MESI:
            dim, val = "durata_mesi", num * _UNITA_DURATA_MESI[unita_raw]
        elif unita_raw in _UNITA_DURATA_ESATTA:
            dim, val = "durata_s", num * _UNITA_DURATA_ESATTA[unita_raw]
        elif unita_raw in _UNITA_CONTEGGIO:
            dim, val = _UNITA_CONTEGGIO[unita_raw], num
        else:
            continue
        op = _normalizza_operatore(m.group("op"))
        out.append({"op": op, "valore": val, "dimensione": dim, "raw": m.group(0).strip(),
                    "span": (m.start(), m.end())})
    return out


def _testo_senza_vincolo(testo: str, vincolo: dict) -> str:
    s, e = vincolo["span"]
    return f"{testo[:s]} {testo[e:]}"


def _intervallo_giorni_mesi(mesi: Decimal) -> tuple[Decimal, Decimal]:
    """Intervallo conservativo in giorni di calendario per `mesi` mesi (12k mesi → [365k, 366k])."""
    anni_interi = int(mesi // 12)
    resto_mesi = mesi - Decimal(anni_interi * 12)
    min_g = Decimal(anni_interi * 365) + resto_mesi * Decimal(28)
    max_g = Decimal(anni_interi * 366) + resto_mesi * Decimal(31)
    return min_g, max_g


def _soggetti_compatibili(testo_b: str, vincolo_b: dict, testo_f: str, vincolo_f: dict) -> bool:
    """True se bozza e fonte parlano dello stesso soggetto (nessun conflitto su ID, ruoli,
    cadenze, criticità o oggetto di dominio). Nel dubbio restituisce False (astensione)."""
    # 1. Sigle / ID strutturati: se presenti su entrambi i lati devono coincidere (almeno intersecare e non divergere).
    sig_b = {m.group(1).upper() for m in VA._RE_SIGLA.finditer(testo_b or "")}
    sig_f = {m.group(1).upper() for m in VA._RE_SIGLA.finditer(testo_f or "")}
    if sig_b and sig_f and sig_b != sig_f:
        return False

    res_b = _testo_senza_vincolo(testo_b or "", vincolo_b)
    res_f = _testo_senza_vincolo(testo_f or "", vincolo_f)

    # 2. Assi semantici incompatibili (es. admin vs utente, giornaliero vs mensile, backup vs log).
    for _, classi in _ASSI_SOGGETTO:
        trov_b = {nome for nome, rx in classi if rx.search(res_b)}
        trov_f = {nome for nome, rx in classi if rx.search(res_f)}
        if trov_b and trov_f and trov_b != trov_f:
            return False

    # 3. Parole di contenuto del soggetto (esclusi ID e stopword): se entrambi i lati nominano un
    #    soggetto esplicito e non condividono né sigla né radice di soggetto → soggetti diversi.
    def _radici(t: str) -> set[str]:
        pulito = VA._RE_SIGLA.sub(" ", t)
        parole = re.findall(r"[a-zàèéìòù]{3,}", pulito.lower())
        return {p[:5] for p in parole if p not in _STOP_SOGGETTO}

    rad_b, rad_f = _radici(res_b), _radici(res_f)
    if rad_b and rad_f and not (rad_b & rad_f):
        # Anche se condividono una sigla (es. CT-01), se i soggetti testuali sono del tutto disgiunti
        # e abbastanza ricchi (>=2 parole ciascuno) meglio astenersi.
        if not sig_b or (len(rad_b) >= 2 and len(rad_f) >= 2):
            return False
    return True


def _confronta_valori_ordinati(op_b: str, op_f: str, cmp_esito: int, raw_b: str, raw_f: str) -> dict | None:
    """Tabella di verità esatta dato `cmp_esito` in {-1 (<), 0 (==), +1 (>)} fra val_b e val_f."""
    if op_b == op_f and cmp_esito == 0:
        return {
            "esito": "supportata",
            "motivazione": f"Vincolo equivalente ({raw_b} ≡ {raw_f}).",
            "affermato": raw_b,
            "fonte": raw_f,
        }
    if (op_b in ("<=", "<") and op_f in (">=", ">")) or (op_b in (">=", ">") and op_f in ("<=", "<")):
        return {
            "esito": "contraddetta",
            "motivazione": f"Direzione del vincolo invertita: la bozza dice '{raw_b}' ({op_b}), la fonte '{raw_f}' ({op_f}).",
            "affermato": raw_b,
            "fonte": raw_f,
        }
    if op_b in ("<=", "<") and op_f in ("<=", "<"):
        if cmp_esito != 0 or op_b != op_f:
            senso = "allenta" if cmp_esito > 0 else "altera"
            return {
                "esito": "contraddetta",
                "motivazione": f"Limite superiore difforme ({senso} la soglia): la bozza afferma '{raw_b}', la fonte richiede '{raw_f}'.",
                "affermato": raw_b,
                "fonte": raw_f,
            }
    if op_b in (">=", ">") and op_f in (">=", ">"):
        if cmp_esito != 0 or op_b != op_f:
            senso = "indebolisce" if cmp_esito < 0 else "altera"
            return {
                "esito": "contraddetta",
                "motivazione": f"Limite inferiore difforme ({senso} il minimo): la bozza afferma '{raw_b}', la fonte richiede '{raw_f}'.",
                "affermato": raw_b,
                "fonte": raw_f,
            }
    if op_b == "==" and op_f == "==" and cmp_esito != 0:
        return {
            "esito": "contraddetta",
            "motivazione": f"Valore difforme: la bozza afferma '{raw_b}', la fonte riporta '{raw_f}'.",
            "affermato": raw_b,
            "fonte": raw_f,
        }
    if op_b == "==" and ((op_f == "<=" and cmp_esito > 0) or (op_f == "<" and cmp_esito >= 0)
                         or (op_f == ">=" and cmp_esito < 0) or (op_f == ">" and cmp_esito <= 0)):
        return {
            "esito": "contraddetta",
            "motivazione": f"Il valore '{raw_b}' viola il vincolo della fonte '{raw_f}'.",
            "affermato": raw_b,
            "fonte": raw_f,
        }
    return None


def valuta_vincolo_comparativo(testo_bozza: str, testo_fonte: str) -> dict | None:
    """Confronto simbolico esatto tra un singolo vincolo nella bozza e un singolo vincolo nella fonte.

    Si astiene (`None`) su:
    - giorni lavorativi/business vs giorni di calendario/solari;
    - negazioni o eccezioni residue (`non`, `senza`, `salvo`, `eccetto`, `deroga`…);
    - soggetti o qualificatori diversi (es. admin vs utenti, backup vs log, CT-01 vs CT-02);
    - più vincoli ambigui o dimensioni incompatibili.
    Tratta `12 mesi` e `1 anno` come equivalenti esatti."""
    vb = estrai_vincolo_numerico(testo_bozza)
    vf = estrai_vincolo_numerico(testo_fonte)
    if len(vb) != 1 or len(vf) != 1:
        return None
    b, f = vb[0], vf[0]

    # Guardia 1: negazioni o clausole di eccezione fuori dall'operatore del vincolo → astensione.
    res_b = _testo_senza_vincolo(testo_bozza or "", b)
    res_f = _testo_senza_vincolo(testo_fonte or "", f)
    if _RE_NEGAZIONE_RESIDUA.search(res_b) or _RE_NEGAZIONE_RESIDUA.search(res_f):
        return None

    # Guardia 2: menzione asimmetrica di giorni lavorativi/business nel contesto → astensione.
    lav_b = b["dimensione"] == "durata_lavorativa_g" or bool(_RE_LAVORATIVI_TESTO.search(testo_bozza or ""))
    lav_f = f["dimensione"] == "durata_lavorativa_g" or bool(_RE_LAVORATIVI_TESTO.search(testo_fonte or ""))
    if lav_b != lav_f:
        return None

    # Guardia 3: verifica compatibilità del soggetto tra bozza e fonte → astensione su soggetti diversi.
    if not _soggetti_compatibili(testo_bozza or "", b, testo_fonte or "", f):
        return None

    # Confronto stessa dimensione (incluso `durata_mesi`: 12 mesi == 1 anno esatto).
    if b["dimensione"] == f["dimensione"]:
        val_b, val_f = b["valore"], f["valore"]
        cmp_esito = 0 if val_b == val_f else (1 if val_b > val_f else -1)
        return _confronta_valori_ordinati(b["op"], f["op"], cmp_esito, b["raw"], f["raw"])

    # Confronto cross-dimensione conservativo fra `durata_s` e `durata_mesi` via intervallo calendario:
    # decide SOLO se gli intervalli sono strettamente disgiunti (mai su 30 giorni vs 1 mese o 365g vs 1 anno).
    if {b["dimensione"], f["dimensione"]} == {"durata_s", "durata_mesi"}:
        if b["dimensione"] == "durata_s":
            g_b = b["valore"] / Decimal(86400)
            min_f, max_f = _intervallo_giorni_mesi(f["valore"])
            if g_b < min_f:
                cmp_esito = -1
            elif g_b > max_f:
                cmp_esito = 1
            else:
                return None
        else:
            min_b, max_b = _intervallo_giorni_mesi(b["valore"])
            g_f = f["valore"] / Decimal(86400)
            if max_b < g_f:
                cmp_esito = -1
            elif min_b > g_f:
                cmp_esito = 1
            else:
                return None
        return _confronta_valori_ordinati(b["op"], f["op"], cmp_esito, b["raw"], f["raw"])

    return None


# ---------- 2. Verificatore deterministico di identificativi / omoglifi (Tableaux-style) ----------

_RE_ID_STRUTTURATO = re.compile(r"\b[A-Z]{2,6}[-_][A-Z0-9]{2,12}(?:[-_][A-Z0-9]{1,8})?\b")
# Solo coppie visivamente omoglife (cifra <-> lettera confondibile o I <-> L):
# differenze fra caratteri reali diversi (es. CT-014 vs CT-015 o BF-1HTJA vs BF-1HTJB) NON scattano mai.
_GRUPPI_OMOGLIFI = (
    frozenset({"0", "O"}),
    frozenset({"1", "I", "L"}),
    frozenset({"5", "S"}),
    frozenset({"8", "B"}),
    frozenset({"2", "Z"}),
)


def _e_coppia_omoglifa(a: str, b: str) -> bool:
    return a != b and any(a in g and b in g for g in _GRUPPI_OMOGLIFI)


def _differiscono_solo_per_omoglifi(a: str, b: str) -> bool:
    if len(a) != len(b) or a == b:
        return False
    differenze = [(x, y) for x, y in zip(a, b) if x != y]
    return bool(differenze) and all(_e_coppia_omoglifa(x, y) for x, y in differenze)


def confronta_identificativi(testo_bozza: str, testo_fonte: str) -> dict | None:
    """Rileva discrepanze di identificativi dovute ESCLUSIVAMENTE a caratteri visivamente omoglifi
    (es. `BF-1HTJ0` vs `BF-1HTJO`, `0`/`O`, `1`/`I`/`L`, `5`/`S`, `8`/`B`, `2`/`Z`).

    Si astiene (`None`) quando gli ID differiscono per un carattere reale non omoglifo
    (es. `CT-014` vs `CT-015`, `AS-101` vs `AS-102`, `BF-1HTJA` vs `BF-1HTJB`)."""
    id_b = _RE_ID_STRUTTURATO.findall(testo_bozza or "")
    id_f = _RE_ID_STRUTTURATO.findall(testo_fonte or "")
    if not id_b or not id_f:
        return None
    set_b, set_f = set(id_b), set(id_f)
    for ib in id_b:
        if ib in set_f:
            continue
        pref_b = ib.split("-")[0].split("_")[0]
        for ifo in id_f:
            if ifo in set_b:
                continue
            pref_f = ifo.split("-")[0].split("_")[0]
            if pref_b != pref_f:
                continue
            if _differiscono_solo_per_omoglifi(ib, ifo):
                return {
                    "esito": "contraddetta",
                    "motivazione": f"Discrepanza omoglifa nell'identificativo: la bozza riporta '{ib}', la fonte '{ifo}'.",
                    "affermato": ib,
                    "fonte": ifo,
                }
    return None


# ---------- 3. Micro-verifica R3 (Simbolico + DCCD) ----------

def verifica_affermazione_r3(
    aff: dict,
    evidenze: list[dict],
    *,
    reg: dict | None = None,
    motore=None,
    modello: str | None = None,
    hw: dict | None = None,
    usa_dccd: bool | None = None,
    finestra: int | None = None,
    chiama=None,
) -> dict:
    """Pipeline R3 a strati per verificare una singola affermazione:
    0. `giudice_tabellare.giudica` (se `reg` fornito);
    0.5. Risolutore simbolico comparativo (`entro`/`almeno`/unità) + controllo omoglifi ID;
    1. Controlli deterministici di `verifica_affermazioni` (Livello 1 Python);
    2. Micro-verifica LLM con DCCD (`motori.chat_dccd`, Reason Free → Constrain Late) se abilitato
       dal regime hardware (dGPU/unificata) o esplicitamente richiesto."""
    testo_aff = aff.get("testo") or ""

    # Livello 0: giudice tabellare deterministico
    if reg is not None:
        v_gt = GT.giudica(aff, reg)
        if v_gt is not None:
            return v_gt

    # Livello 0.5: risolutore simbolico comparativo & controllo omoglifi sugli ID
    if evidenze and not aff.get("da_verificare_visivo"):
        ev_non_vis = [e for e in evidenze if not e.get("da_verificare_visivo")]
        if len(ev_non_vis) == 1:
            ev0 = ev_non_vis[0]
            testo_ev = ev0.get("testo") or ""
            v_id = confronta_identificativi(testo_aff, testo_ev)
            if v_id is not None:
                return {
                    "esito": v_id["esito"],
                    "metodo": "python_simbolico_id",
                    "confidenza": "deterministica",
                    "id_fonte": ev0.get("id_blocco") or ev0.get("ev_id") or "",
                    "file_fonte": ev0.get("file") or "",
                    "riga_fonte": ev0.get("riga_originale") or testo_ev,
                    "valore_affermato": v_id["affermato"],
                    "valore_fonte": v_id["fonte"],
                    "motivazione": v_id["motivazione"],
                    "da_verificare_visivo": False,
                    "tracce": [],
                }
            # Se condividono la stessa sigla di controllo (o nessuna sigla ambigua), applica il risolutore comparativo.
            sig_a = {m.group(1).upper() for m in VA._RE_SIGLA.finditer(testo_aff)}
            sig_e = {m.group(1).upper() for m in VA._RE_SIGLA.finditer(testo_ev)}
            if not sig_a or (sig_a & sig_e):
                v_cmp = valuta_vincolo_comparativo(testo_aff, testo_ev)
                if v_cmp is not None:
                    return {
                        "esito": v_cmp["esito"],
                        "metodo": "python_simbolico_vincolo",
                        "confidenza": "deterministica",
                        "id_fonte": ev0.get("id_blocco") or ev0.get("ev_id") or "",
                        "file_fonte": ev0.get("file") or "",
                        "riga_fonte": ev0.get("riga_originale") or testo_ev,
                        "valore_affermato": v_cmp["affermato"],
                        "valore_fonte": v_cmp["fonte"],
                        "motivazione": v_cmp["motivazione"],
                        "da_verificare_visivo": False,
                        "tracce": [],
                    }

    # Livello 1 + Livello 2 (con DCCD opzionale in base al regime hardware)
    if motore is None and chiama is None:
        return VA.verifica_affermazione(aff, evidenze, chiama_modello=None)

    regime = hardware.regime_esecuzione(hw or {"ram_gib": 16.0, "gpu": []})
    attiva_dccd = regime["dccd_consigliato"] if usa_dccd is None else bool(usa_dccd)

    def _adapter_llm(sistema: str, utente: str, *, schema_json: dict | None = None, logprobs: bool = False):
        messaggi = motori.ordina_prefisso_canonico(sistema, "", utente)
        if attiva_dccd and schema_json is not None:
            return motori.chat_dccd(
                motore, modello or "", messaggi, schema_json,
                logprobs=logprobs, finestra=finestra, chiama=chiama,
            )
        fn = chiama or motori.chat_completa
        kw = {"temperatura": 0.0, "max_token": 1024, "schema_json": schema_json, "logprobs": logprobs}
        if finestra is not None:
            kw["finestra"] = finestra
        return fn(motore, modello or "", messaggi, **kw)

    ris = VA.verifica_affermazione(aff, evidenze, chiama_modello=_adapter_llm)
    if isinstance(ris, dict) and ris.get("metodo") == "modello":
        ris["dccd_attivo"] = attiva_dccd
    return ris


# ---------- 4. Falsificatore avversariale a contesto pulito ancorato a span ----------

PROMPT_FALSIFICATORE = """Sei un revisore indipendente a contesto pulito. Un controllo automatico ha segnalato un possibile errore in una frase della bozza rispetto alle evidenze dei documenti.
Il tuo UNICO compito è verificare se il rilievo è un FALSO POSITIVO guardando direttamente le evidenze.
Regole ferree:
1. Puoi contestare il rilievo (`falsificato: true`) SOLO se trovi nelle evidenze una citazione letterale esatta che conferma la frase della bozza (o smentisce l'errore segnalato).
2. `citazione_letterale` DEVE essere copiata parola per parola dall'evidenza `id_evidenza` (almeno 12 caratteri). Non parafrasare e non inventare.
3. Se il rilievo è fondato o non c'è prova letterale contraria, rispondi con `falsificato: false`.
4. Rispondi SOLO in JSON secondo lo schema."""


def _schema_falsificatore(ev_ids: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "motivazione": {"type": "string"},
            "id_evidenza": {"type": ["string", "null"], "enum": [*ev_ids, None]},
            "citazione_letterale": {"type": "string"},
            "falsificato": {"type": "boolean"},
        },
        "required": ["motivazione", "id_evidenza", "citazione_letterale", "falsificato"],
        "additionalProperties": False,
    }


def _norm_span(testo: str) -> str:
    return " ".join(re.sub(r"[^\w%€$.,:/-]+", " ", (testo or "").lower()).split())


def citazione_presente_in_evidenza(citazione: str, evidenza: dict, *, min_caratteri: int = 12) -> bool:
    """Verifica deterministica in Python: la citazione normalizzata deve comparire verbatim
    nel testo dell'evidenza indicata e avere almeno `min_caratteri` caratteri."""
    c_norm = _norm_span(citazione)
    if len(c_norm) < min_caratteri:
        return False
    testi = " ".join(str(evidenza.get(k) or "") for k in ("testo", "riga_originale"))
    return c_norm in _norm_span(testi)


def falsifica_rilievo_ancorato(
    aff: dict,
    verdetto: dict,
    evidenze: list[dict],
    *,
    motore,
    modello: str,
    usa_dccd: bool = False,
    finestra: int | None = None,
    chiama=None,
) -> dict:
    """Passaggio avversariale a contesto pulito su un rilievo LLM (`contraddetta`/`non_riscontrata`).

    Non interviene mai su verdetti deterministici (`confidenza == 'deterministica'`).
    Accetta la falsificazione SOLO se:
    - `id_evidenza` appartiene alle evidenze fornite;
    - `citazione_letterale` è verificata letteralmente in Python dentro quell'evidenza.
    """
    if verdetto.get("confidenza") == "deterministica" or verdetto.get("esito") not in ("contraddetta", "non_riscontrata"):
        return {"falsificato": False, "verificato_in_codice": False, "motivo": "non applicabile"}
    if not evidenze:
        return {"falsificato": False, "verificato_in_codice": False, "motivo": "nessuna evidenza"}

    ev_mappa = {e["ev_id"]: e for e in evidenze if e.get("ev_id")}
    ev_ids = list(ev_mappa)
    if not ev_ids:
        return {"falsificato": False, "verificato_in_codice": False, "motivo": "evidenze senza id"}

    schema = _schema_falsificatore(ev_ids)
    blocco_ev = "\n".join(f"[{eid}] ({ev_mappa[eid].get('file') or ''}): {ev_mappa[eid].get('testo') or ''}" for eid in ev_ids)
    utente = (
        f"FRASE DELLA BOZZA:\n<<<\n{aff.get('testo') or ''}\n>>>\n\n"
        f"RILIEVO DA VERIFICARE:\n- esito: {verdetto.get('esito')}\n- motivazione: {verdetto.get('motivazione') or ''}\n\n"
        f"EVIDENZE:\n{blocco_ev}"
    )
    messaggi = motori.ordina_prefisso_canonico(PROMPT_FALSIFICATORE, "", utente)
    try:
        if usa_dccd:
            testo, _ = motori.chat_dccd(motore, modello, messaggi, schema, finestra=finestra, chiama=chiama)
        else:
            fn = chiama or motori.chat_completa
            kw = {"temperatura": 0.0, "max_token": 600, "schema_json": schema}
            if finestra is not None:
                kw["finestra"] = finestra
            testo, _ = fn(motore, modello, messaggi, **kw)
        dato = motori.estrai_json(testo or "")
    except Exception as e:  # noqa: BLE001
        return {"falsificato": False, "verificato_in_codice": False, "motivo": f"errore modello: {type(e).__name__}"}

    if not isinstance(dato, dict) or not dato.get("falsificato"):
        return {"falsificato": False, "verificato_in_codice": False,
                "motivo": str((dato or {}).get("motivazione") or "rilievo confermato")}

    eid = dato.get("id_evidenza")
    cit = str(dato.get("citazione_letterale") or "").strip()
    if eid not in ev_mappa:
        return {"falsificato": False, "verificato_in_codice": False,
                "motivo": "falsificazione scartata: id_evidenza non valido"}
    if not citazione_presente_in_evidenza(cit, ev_mappa[eid]):
        return {"falsificato": False, "verificato_in_codice": False,
                "motivo": "falsificazione scartata: citazione letterale non trovata nell'evidenza"}

    return {
        "falsificato": True,
        "verificato_in_codice": True,
        "id_evidenza": eid,
        "citazione_letterale": cit,
        "motivo": str(dato.get("motivazione") or "smentito da citazione letterale verificata"),
    }
