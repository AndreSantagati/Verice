"""
LLM Recorder locale per audit e ottimizzazione: SQLite leggero, mascherato e a retention limitata.

- **Privacy-first:** non salva MAI il testo grezzo completo del prompt o della risposta; conserva
  solo metadati strutturati (modello, durata, token, tok/s, stato schema/confidenza, `sha256_prompt`
  e una breve `anteprima_mascherata` di al più 120 caratteri sempre ripulita da segreti, token,
  password, email e credenziali in URL).
- **Retention limitata:** mantiene al massimo `MAX_VOCI` (500) voci più recenti eliminando
  automaticamente le più vecchie a ogni inserimento.
- **Resiliente:** `registra()` è best-effort e non solleva mai eccezioni verso chi chiama: un
  errore di I/O su disco non interrompe mai una generazione LLM.

Solo libreria standard + `utilita_verifica` (nucleo), compatibile Python 3.11+.
"""
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from .utilita_verifica import Libreria, carica_regole

_log = logging.getLogger(__name__)

VERSIONE_SCHEMA = 1
MAX_VOCI = 500
MAX_ANTEPRIMA = 120
NOME_FILE = "audit_llm.sqlite"
NASCOSTO = "[nascosto]"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chiamate_llm (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    origine TEXT NOT NULL DEFAULT 'chat',
    motore TEXT NOT NULL DEFAULT '',
    modello TEXT NOT NULL DEFAULT '',
    esito TEXT NOT NULL DEFAULT 'ok',
    durata_ms REAL NOT NULL DEFAULT 0.0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    eval_tokens INTEGER NOT NULL DEFAULT 0,
    tok_s REAL,
    prompt_cache_hit INTEGER,
    schema_vincolato INTEGER NOT NULL DEFAULT 0,
    schema_fallback INTEGER NOT NULL DEFAULT 0,
    confidenza_media REAL,
    confidenza_bassa INTEGER NOT NULL DEFAULT 0,
    avvisi_json TEXT NOT NULL DEFAULT '[]',
    sha256_prompt TEXT NOT NULL DEFAULT '',
    anteprima_mascherata TEXT NOT NULL DEFAULT ''
);
"""

# Pattern deterministici aggiuntivi per la pulizia dei testi nel registro di audit.
_RE_URL_CRED = re.compile(r"(https?://)[^\s/@:]+:[^\s/@]+@", re.I)
_RE_QUERY_SEGRETO = re.compile(
    r"([?&](?:token|access_token|api[_-]?key|apikey|password|passwd|pwd|secret|auth|session[_-]?id|sid)=)[^&#\s\"']+",
    re.I,
)
_RE_BEARER = re.compile(r"(?i)\b((?:authorization\s*:\s*)?(?:bearer|basic|digest|token)\s+)\S+")
_RE_TOKEN_NOTO = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pou]_[A-Za-z0-9_]{16,}|glpat-[A-Za-z0-9_-]{12,}|AKIA[0-9A-Z]{16})\b")
_RE_CHIAVE_VALORE = re.compile(
    r"(?i)\b((?:password|passwd|pwd|secret|api[_-]?key|apikey|token|key)\s*[=:]\s*)(?!\[nascosto\])(?:\"[^\"]*\"|'[^']*'|\S+)"
)
_RE_COOKIE = re.compile(r"(?i)((?:set-)?cookie\s*:\s*[^=;\s]+=)[^;\r\n]+")
_RE_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

_LIBRERIA_LOCK = threading.Lock()
_LIBRERIA_CACHE: Libreria | None = None


def _libreria_maschera() -> Libreria | None:
    global _LIBRERIA_CACHE
    with _LIBRERIA_LOCK:
        if _LIBRERIA_CACHE is None:
            try:
                _LIBRERIA_CACHE = Libreria(carica_regole())
            except Exception:  # noqa: BLE001 — fallback ai soli regex integrati
                return None
        return _LIBRERIA_CACHE


def maschera_testo_audit(testo: str) -> str:
    """Maschera segreti, token, password, cookie, credenziali URL ed email in modo deterministico."""
    t = str(testo or "")
    if not t:
        return ""
    lib = _libreria_maschera()
    if lib is not None:
        t = lib.maschera(t)
    t = _RE_URL_CRED.sub(r"\1" + NASCOSTO + "@", t)
    t = _RE_QUERY_SEGRETO.sub(r"\1" + NASCOSTO, t)
    t = _RE_BEARER.sub(r"\1" + NASCOSTO, t)
    t = _RE_TOKEN_NOTO.sub(NASCOSTO, t)
    t = _RE_COOKIE.sub(r"\1" + NASCOSTO, t)
    t = _RE_CHIAVE_VALORE.sub(r"\1" + NASCOSTO, t)
    t = _RE_EMAIL.sub("[email]", t)
    return t


def hash_messaggi(messaggi) -> str:
    """Impronta SHA-256 del prompt (tracciabilità senza salvare testi riservati)."""
    try:
        grezzo = json.dumps(messaggi or [], ensure_ascii=False, sort_keys=True, default=str)
    except Exception:  # noqa: BLE001
        grezzo = str(messaggi or "")
    return hashlib.sha256(grezzo.encode("utf-8", "replace")).hexdigest()


def anteprima_da_testo(testo: str, massimo: int = MAX_ANTEPRIMA) -> str:
    """Ultima riga non vuota (o testo compatto), mascherata e tagliata a `massimo` caratteri."""
    righe = [r.strip() for r in str(testo or "").splitlines() if r.strip()]
    ultima = righe[-1] if righe else ""
    pulita = re.sub(r"\s+", " ", maschera_testo_audit(ultima)).strip()
    return pulita if len(pulita) <= massimo else pulita[:massimo] + "…"


class RegistratoreLLM:
    """Archivio SQLite locale, thread-safe e a retention fissa per le chiamate ai modelli locali."""

    def __init__(self, cartella_dati: str | Path, *, max_voci: int = MAX_VOCI):
        self.cartella = Path(cartella_dati)
        self.percorso = self.cartella / NOME_FILE
        self.max_voci = max(1, int(max_voci))
        self._lock = threading.Lock()
        self._inizializzato = False

    def _connetti(self) -> sqlite3.Connection:
        self.cartella.mkdir(parents=True, exist_ok=True)
        if not self.percorso.exists():
            os.close(os.open(self.percorso, os.O_RDWR | os.O_CREAT, 0o600))
        conn = sqlite3.connect(str(self.percorso), timeout=5.0)
        conn.row_factory = sqlite3.Row
        if not self._inizializzato:
            conn.executescript(_SCHEMA)
            conn.execute(f"PRAGMA user_version = {VERSIONE_SCHEMA}")
            self._inizializzato = True
        return conn

    def registra(self, evento: dict) -> bool:
        """Salva i metadati di una chiamata LLM e applica la retention `MAX_VOCI`. Mai bloccante."""
        if not isinstance(evento, dict):
            return False
        try:
            ts = str(evento.get("timestamp") or datetime.now(timezone.utc).isoformat(timespec="seconds"))
            origine = maschera_testo_audit(str(evento.get("origine") or "chat"))[:40]
            motore = maschera_testo_audit(str(evento.get("motore") or ""))[:40]
            modello = maschera_testo_audit(str(evento.get("modello") or ""))[:160]
            esito_raw = str(evento.get("esito") or "ok").lower()
            esito = esito_raw if esito_raw in ("ok", "errore", "interrotto") else "ok"
            durata_ms = float(evento.get("durata_ms") or 0.0)
            prompt_tokens = int(evento.get("prompt_tokens") or 0)
            eval_tokens = int(evento.get("eval_tokens") or 0)
            tok_s_raw = evento.get("tok_s")
            tok_s = round(float(tok_s_raw), 2) if isinstance(tok_s_raw, (int, float)) and not isinstance(tok_s_raw, bool) else None
            pch_raw = evento.get("prompt_cache_hit")
            prompt_cache_hit = None if pch_raw is None else (1 if pch_raw else 0)
            schema_vincolato = 1 if evento.get("schema_vincolato") else 0
            schema_fallback = 1 if evento.get("schema_fallback") else 0
            cm_raw = evento.get("confidenza_media")
            confidenza_media = round(float(cm_raw), 4) if isinstance(cm_raw, (int, float)) and not isinstance(cm_raw, bool) else None
            confidenza_bassa = 1 if evento.get("confidenza_bassa") else 0
            avvisi = [
                re.sub(r"\s+", " ", maschera_testo_audit(str(a))).strip()[:200]
                for a in (evento.get("avvisi") or [])
                if str(a or "").strip()
            ][:10]
            sha256_prompt = str(evento.get("sha256_prompt") or "")[:64]
            anteprima_src = evento.get("anteprima_mascherata") if "anteprima_mascherata" in evento else evento.get("anteprima", "")
            anteprima = anteprima_da_testo(str(anteprima_src or ""))

            with self._lock:
                conn = self._connetti()
                try:
                    with conn:
                        conn.execute(
                            "INSERT INTO chiamate_llm (timestamp, origine, motore, modello, esito, durata_ms, "
                            "prompt_tokens, eval_tokens, tok_s, prompt_cache_hit, schema_vincolato, schema_fallback, "
                            "confidenza_media, confidenza_bassa, avvisi_json, sha256_prompt, anteprima_mascherata) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                ts, origine, motore, modello, esito, round(durata_ms, 1),
                                prompt_tokens, eval_tokens, tok_s, prompt_cache_hit, schema_vincolato, schema_fallback,
                                confidenza_media, confidenza_bassa, json.dumps(avvisi, ensure_ascii=False),
                                sha256_prompt, anteprima,
                            ),
                        )
                        conn.execute(
                            "DELETE FROM chiamate_llm WHERE id NOT IN "
                            "(SELECT id FROM chiamate_llm ORDER BY id DESC LIMIT ?)",
                            (self.max_voci,),
                        )
                finally:
                    conn.close()
            return True
        except Exception as e:  # noqa: BLE001 — best-effort: non blocca mai la generazione LLM
            _log.warning("audit_llm: registrazione saltata (%s)", type(e).__name__)
            return False

    def elenco(self, limite: int = 50, modello: str | None = None, origine: str | None = None) -> list[dict]:
        """Ultime `limite` chiamate ordinate per `id DESC`, filtrabili per modello e origine."""
        n = max(1, min(int(limite or 50), self.max_voci))
        clausole, parametri = [], []
        if modello:
            clausole.append("modello = ?")
            parametri.append(str(modello))
        if origine:
            clausole.append("origine = ?")
            parametri.append(str(origine))
        where = (" WHERE " + " AND ".join(clausole)) if clausole else ""
        with self._lock:
            if not self.percorso.is_file():
                return []
            conn = self._connetti()
            try:
                righe = conn.execute(
                    f"SELECT * FROM chiamate_llm{where} ORDER BY id DESC LIMIT ?",
                    (*parametri, n),
                ).fetchall()
            finally:
                conn.close()
        out = []
        for r in righe:
            try:
                avvisi = json.loads(r["avvisi_json"] or "[]")
            except ValueError:
                avvisi = []
            out.append({
                "id": r["id"],
                "timestamp": r["timestamp"],
                "origine": r["origine"],
                "motore": r["motore"],
                "modello": r["modello"],
                "esito": r["esito"],
                "durata_ms": r["durata_ms"],
                "prompt_tokens": r["prompt_tokens"],
                "eval_tokens": r["eval_tokens"],
                "tok_s": r["tok_s"],
                "prompt_cache_hit": None if r["prompt_cache_hit"] is None else bool(r["prompt_cache_hit"]),
                "schema_vincolato": bool(r["schema_vincolato"]),
                "schema_fallback": bool(r["schema_fallback"]),
                "confidenza_media": r["confidenza_media"],
                "confidenza_bassa": bool(r["confidenza_bassa"]),
                "avvisi": avvisi,
                "sha256_prompt": r["sha256_prompt"],
                "anteprima_mascherata": r["anteprima_mascherata"],
            })
        return out

    def riepilogo(self) -> dict:
        """Totali aggregati e ripartizione per modello."""
        vuoto = {
            "totale_chiamate": 0,
            "prompt_tokens_totali": 0,
            "eval_tokens_totali": 0,
            "tok_s_medio": None,
            "errori": 0,
            "per_modello": [],
        }
        with self._lock:
            if not self.percorso.is_file():
                return vuoto
            conn = self._connetti()
            try:
                tot = conn.execute(
                    "SELECT COUNT(*) AS n, COALESCE(SUM(prompt_tokens), 0) AS pt, "
                    "COALESCE(SUM(eval_tokens), 0) AS et, AVG(tok_s) AS ts, "
                    "COALESCE(SUM(CASE WHEN esito = 'errore' THEN 1 ELSE 0 END), 0) AS err "
                    "FROM chiamate_llm"
                ).fetchone()
                per = conn.execute(
                    "SELECT modello, COUNT(*) AS n, COALESCE(SUM(eval_tokens), 0) AS et, AVG(tok_s) AS ts "
                    "FROM chiamate_llm GROUP BY modello ORDER BY n DESC, modello ASC"
                ).fetchall()
            finally:
                conn.close()
        return {
            "totale_chiamate": int(tot["n"] or 0),
            "prompt_tokens_totali": int(tot["pt"] or 0),
            "eval_tokens_totali": int(tot["et"] or 0),
            "tok_s_medio": round(float(tot["ts"]), 2) if tot["ts"] is not None else None,
            "errori": int(tot["err"] or 0),
            "per_modello": [
                {
                    "modello": r["modello"],
                    "chiamate": int(r["n"] or 0),
                    "eval_tokens": int(r["et"] or 0),
                    "tok_s_medio": round(float(r["ts"]), 2) if r["ts"] is not None else None,
                }
                for r in per
            ],
        }

    def svuota(self) -> None:
        """Elimina tutte le voci dal registro locale."""
        with self._lock:
            if not self.percorso.is_file():
                return
            conn = self._connetti()
            try:
                with conn:
                    conn.execute("DELETE FROM chiamate_llm")
                try:
                    conn.execute("VACUUM")
                except sqlite3.Error:
                    pass
            finally:
                conn.close()
