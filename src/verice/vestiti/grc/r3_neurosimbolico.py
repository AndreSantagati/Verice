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

# Moltiplicatori verso secondi per durate canoniche (mese commerciale 30g, anno 365g).
_UNITA_DURATA: dict[str, Decimal] = {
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
    "mese": Decimal(2592000), "mesi": Decimal(2592000),
    "month": Decimal(2592000), "months": Decimal(2592000),
    "anno": Decimal(31536000), "anni": Decimal(31536000),
    "year": Decimal(31536000), "years": Decimal(31536000),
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
    r"(?P<unita>%|percento|second[oi]|seconds?|sec|minut[oi]|minutes?|min|or[ae]|hours?|"
    r"giorn[oi]|days?|gg|settiman[ae]|weeks?|mes[ei]|months?|ann[oi]|years?|"
    r"caratter[ei]|characters?|chars|bits?|bytes?|tentativ[oi]|attempts?|fattor[ei]|factors?|[hgs])(?![a-z])",
    re.I,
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
    """Estrae vincoli `(op, valore_canonico, dimensione, raw)` da una frase o cella di policy."""
    out = []
    for m in _RE_OP_VAL.finditer(testo or ""):
        unita_raw = (m.group("unita") or "").lower().strip()
        num_s = m.group("num").replace(",", ".")
        try:
            num = Decimal(num_s)
        except InvalidOperation:
            continue
        if unita_raw in _UNITA_DURATA:
            dim, val = "durata_s", num * _UNITA_DURATA[unita_raw]
        elif unita_raw in _UNITA_CONTEGGIO:
            dim, val = _UNITA_CONTEGGIO[unita_raw], num
        else:
            continue
        op = _normalizza_operatore(m.group("op"))
        out.append({"op": op, "valore": val, "dimensione": dim, "raw": m.group(0).strip()})
    return out


def valuta_vincolo_comparativo(testo_bozza: str, testo_fonte: str) -> dict | None:
    """Confronto simbolico esatto tra un singolo vincolo nella bozza e un singolo vincolo nella fonte.

    Restituisce `{"esito": "supportata"|"contraddetta", "motivazione", "affermato", "fonte"}`
    oppure `None` se ci sono più vincoli ambigui, dimensioni incompatibili o casi dubbi."""
    vb = estrai_vincolo_numerico(testo_bozza)
    vf = estrai_vincolo_numerico(testo_fonte)
    if len(vb) != 1 or len(vf) != 1:
        return None
    b, f = vb[0], vf[0]
    if b["dimensione"] != f["dimensione"]:
        return None
    # Se entrambi sono uguaglianze pure con unità diverse (es. «72 ore» vs «3 giorni») decide comunque!
    op_b, val_b = b["op"], b["valore"]
    op_f, val_f = f["op"], f["valore"]

    # Caso 1: identici in operatore e valore canonico (anche con unità diverse: 72 ore == 3 giorni).
    if op_b == op_f and val_b == val_f:
        return {
            "esito": "supportata",
            "motivazione": f"Vincolo equivalente ({b['raw']} ≡ {f['raw']}).",
            "affermato": b["raw"],
            "fonte": f["raw"],
        }

    # Caso 2: direzioni opposte di disuguaglianza (es. <= vs >=) → contraddizione certa.
    if (op_b in ("<=", "<") and op_f in (">=", ">")) or (op_b in (">=", ">") and op_f in ("<=", "<")):
        return {
            "esito": "contraddetta",
            "motivazione": f"Direzione del vincolo invertita: la bozza dice '{b['raw']}' ({op_b}), la fonte '{f['raw']}' ({op_f}).",
            "affermato": b["raw"],
            "fonte": f["raw"],
        }

    # Caso 3: stessa famiglia di limite superiore (<= / <) con valori diversi.
    if op_b in ("<=", "<") and op_f in ("<=", "<"):
        if val_b != val_f or op_b != op_f:
            senso = "allenta" if val_b > val_f else "altera"
            return {
                "esito": "contraddetta",
                "motivazione": f"Limite superiore difforme ({senso} la soglia): la bozza afferma '{b['raw']}', la fonte richiede '{f['raw']}'.",
                "affermato": b["raw"],
                "fonte": f["raw"],
            }

    # Caso 4: stessa famiglia di limite inferiore (>= / >) con valori diversi.
    if op_b in (">=", ">") and op_f in (">=", ">"):
        if val_b != val_f or op_b != op_f:
            senso = "indebolisce" if val_b < val_f else "altera"
            return {
                "esito": "contraddetta",
                "motivazione": f"Limite inferiore difforme ({senso} il minimo): la bozza afferma '{b['raw']}', la fonte richiede '{f['raw']}'.",
                "affermato": b["raw"],
                "fonte": f["raw"],
            }

    # Caso 5: uguaglianza esatta vs uguaglianza esatta con valore canonico diverso.
    if op_b == "==" and op_f == "==" and val_b != val_f:
        return {
            "esito": "contraddetta",
            "motivazione": f"Valore difforme: la bozza afferma '{b['raw']}', la fonte riporta '{f['raw']}'.",
            "affermato": b["raw"],
            "fonte": f["raw"],
        }

    # Caso 6: bozza afferma un valore puntuale che viola apertamente il limite della fonte.
    if op_b == "==" and ((op_f == "<=" and val_b > val_f) or (op_f == "<" and val_b >= val_f)
                         or (op_f == ">=" and val_b < val_f) or (op_f == ">" and val_b <= val_f)):
        return {
            "esito": "contraddetta",
            "motivazione": f"Il valore '{b['raw']}' viola il vincolo della fonte '{f['raw']}'.",
            "affermato": b["raw"],
            "fonte": f["raw"],
        }
    return None


# ---------- 2. Verificatore deterministico di identificativi / omoglifi (Tableaux-style) ----------

_RE_ID_STRUTTURATO = re.compile(r"\b[A-Z]{2,6}[-_][A-Z0-9]{2,12}(?:[-_][A-Z0-9]{1,8})?\b")
_OMOGLIFI = str.maketrans({"O": "0", "I": "1", "L": "1", "S": "5", "B": "8"})


def _distanza_hamming(a: str, b: str) -> int:
    if len(a) != len(b):
        return 99
    return sum(1 for x, y in zip(a, b) if x != y)


def confronta_identificativi(testo_bozza: str, testo_fonte: str) -> dict | None:
    """Rileva discrepanze sottili di identificativi strutturati (es. `BF-1HTJ0` vs `BF-1HTJO`),
    che gli LLM piccoli spesso confondono. Restituisce una contraddizione deterministica solo
    quando un ID nella bozza differisce da uno nella fonte per omoglifi o 1 singolo carattere."""
    id_b = _RE_ID_STRUTTURATO.findall(testo_bozza or "")
    id_f = _RE_ID_STRUTTURATO.findall(testo_fonte or "")
    if not id_b or not id_f:
        return None
    set_f = set(id_f)
    for ib in id_b:
        if ib in set_f:
            continue
        pref_b = ib.split("-")[0].split("_")[0]
        for ifo in id_f:
            pref_f = ifo.split("-")[0].split("_")[0]
            if pref_b != pref_f or len(ib) != len(ifo):
                continue
            if ib.translate(_OMOGLIFI) == ifo.translate(_OMOGLIFI) or _distanza_hamming(ib, ifo) == 1:
                return {
                    "esito": "contraddetta",
                    "motivazione": f"Discrepanza nell'identificativo: la bozza riporta '{ib}', la fonte '{ifo}'.",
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
