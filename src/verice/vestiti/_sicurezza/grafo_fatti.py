"""
Grafo dei fatti di sicurezza: asset, fatti, ricevute e relazioni in SQLite, senza server.

Separa quello che un programma ha osservato (`origine` «osservato»), quello che un programma ha
dedotto dai fatti («calcolato», le catene del correlatore) e quello che dice un modello
(«proposto_llm»). Ogni fatto ha almeno una ricevuta: il punto del file o dell'output da cui viene,
con l'estratto e la sua impronta.

- **Segreti.** `_inserisci_ricevuta` e gli altri punti di scrittura passano sempre da `maschera`: chi
  chiama non può dimenticarsene. L'impronta SHA-256 è dell'estratto GIÀ mascherato: quella
  dell'originale permetterebbe di indovinare una password corta provandole tutte.
- **Deduplica.** Un problema trovato da più motori nello stesso punto è un fatto solo con più
  ricevute (`multi_motore`). Si fondono solo rilievi di motori DIVERSI, con la stessa classe di
  debolezza (`classe_di`), sullo stesso file e con le righe che si toccano (FINESTRA_RIGHE); due
  problemi dello stesso motore restano sempre due fatti. L'esito non dipende dall'ordine d'arrivo.

Solo libreria standard, nessuna rete.
"""
import hashlib
import json
import os
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from ...utilita_verifica import ORDINE_SEVERITA, SEVERITA, Libreria, carica_regole
from ..pentester.evidenze import maschera_credenziali

VERSIONE_SCHEMA = 1
TIPI_ASSET = ("file", "dipendenza", "host", "porta", "servizio", "endpoint", "bersaglio", "categoria")
ORIGINI = ("osservato", "calcolato", "proposto_llm")
STATI_VERIFICA = ("verificato", "da_rivedere", "falso_positivo")
TIPI_RICEVUTA = ("estratto_file", "output_tool", "comando_eseguito")
TIPI_ARCO = ("usa_dipendenza", "espone_servizio", "condivide_cwe", "amplifica_rischio", "testa_categoria")
# L'ordine in cui i motori scrivono nel grafo: il primo che trova un problema gli dà titolo e regola.
ORDINE_MOTORI = ("verice", "bandit", "semgrep", "trivy", "nmap", "http", "pentester", "valutatore_tool", "ai_pentester")
MOTORE_CATENE = "correlatore"
FINESTRA_RIGHE = 2            # righe di distanza ammesse fra due motori che indicano lo stesso punto
MAX_ESTRATTO = 240
MAX_TITOLO = 300
NASCOSTO = "[nascosto]"
CLASSE_CREDENZIALI = "CWE-798"

# CWE che motori diversi usano per la stessa debolezza.
_CLASSI = {"CWE-259": CLASSE_CREDENZIALI, "CWE-321": CLASSE_CREDENZIALI, "CWE-94": "CWE-95", "CWE-326": "CWE-327",
           "CWE-328": "CWE-327", "CWE-916": "CWE-327", "CWE-605": "CWE-1327"}
# Regole che dichiarano una CWE più larga del problema che trovano (verificato sull'uscita di bandit
# 1.9.4 e trivy 0.77.0: eval è CWE-78, yaml.load CWE-20, il debug di Flask CWE-94).
_CLASSI_REGOLA = {"bandit_b102": "CWE-95", "bandit_b307": "CWE-95", "bandit_b201": "CWE-489", "bandit_b506": "CWE-502",
                  "trivy_ds_0001": "CWE-494", "trivy_ds_0002": "CWE-250"}


def _in(colonna: str, valori) -> str:
    return f"CHECK ({colonna} IN ({', '.join(repr(v) for v in valori)}))"


SCHEMA = f"""
CREATE TABLE IF NOT EXISTS scansioni (
    id INTEGER PRIMARY KEY, timestamp TEXT NOT NULL, target_hash TEXT NOT NULL,
    motori_usati_json TEXT NOT NULL DEFAULT '[]',
    stato TEXT NOT NULL DEFAULT 'in_corso' CHECK (stato IN ('in_corso', 'completa', 'parziale')));
CREATE TABLE IF NOT EXISTS asset (
    id INTEGER PRIMARY KEY, scansione_id INTEGER NOT NULL REFERENCES scansioni(id) ON DELETE CASCADE,
    tipo TEXT NOT NULL {_in('tipo', TIPI_ASSET)}, chiave_canonica TEXT NOT NULL,
    metadati_json TEXT NOT NULL DEFAULT '{{}}', UNIQUE (scansione_id, tipo, chiave_canonica));
CREATE TABLE IF NOT EXISTS fatti (
    id INTEGER PRIMARY KEY, scansione_id INTEGER NOT NULL REFERENCES scansioni(id) ON DELETE CASCADE,
    asset_id INTEGER NOT NULL REFERENCES asset(id) ON DELETE CASCADE, id_breve TEXT,
    origine TEXT NOT NULL {_in('origine', ORIGINI)}, motore TEXT NOT NULL, regola_id TEXT NOT NULL,
    cwe TEXT, cve TEXT, classe TEXT NOT NULL, severita TEXT NOT NULL {_in('severita', SEVERITA)}, titolo TEXT NOT NULL,
    riga_inizio INTEGER NOT NULL DEFAULT 0, riga_fine INTEGER NOT NULL DEFAULT 0,
    stato_verifica TEXT NOT NULL DEFAULT 'da_rivedere' {_in('stato_verifica', STATI_VERIFICA)},
    multi_motore INTEGER NOT NULL DEFAULT 0, confidenza TEXT NOT NULL DEFAULT 'media',
    dettagli_json TEXT NOT NULL DEFAULT '{{}}', fingerprint TEXT NOT NULL, UNIQUE (scansione_id, fingerprint));
CREATE INDEX IF NOT EXISTS fatti_per_asset ON fatti (asset_id, classe);
CREATE TABLE IF NOT EXISTS ricevute (
    id INTEGER PRIMARY KEY, fatto_id INTEGER NOT NULL REFERENCES fatti(id) ON DELETE CASCADE,
    tipo TEXT NOT NULL {_in('tipo', TIPI_RICEVUTA)}, motore TEXT NOT NULL, regola_id TEXT NOT NULL,
    percorso_o_sorgente TEXT NOT NULL, riga_inizio INTEGER NOT NULL DEFAULT 0, riga_fine INTEGER NOT NULL DEFAULT 0,
    estratto_mascherato TEXT NOT NULL, sha256_estratto TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ricevute_per_fatto ON ricevute (fatto_id);
CREATE TABLE IF NOT EXISTS relazioni (
    id INTEGER PRIMARY KEY, scansione_id INTEGER NOT NULL REFERENCES scansioni(id) ON DELETE CASCADE,
    sorgente_id INTEGER NOT NULL REFERENCES asset(id) ON DELETE CASCADE,
    destinazione_id INTEGER NOT NULL REFERENCES asset(id) ON DELETE CASCADE,
    tipo_arco TEXT NOT NULL {_in('tipo_arco', TIPI_ARCO)},
    UNIQUE (scansione_id, sorgente_id, destinazione_id, tipo_arco));
CREATE TABLE IF NOT EXISTS catene_fatti (
    catena_id INTEGER NOT NULL REFERENCES fatti(id) ON DELETE CASCADE,
    fatto_id INTEGER NOT NULL REFERENCES fatti(id) ON DELETE CASCADE, posto INTEGER NOT NULL,
    PRIMARY KEY (catena_id, fatto_id));
"""


@dataclass
class Rilievo:
    """Quello che un motore dice di un punto preciso: la forma comune (asset, fatto, ricevuta).

    Con `regola` vuota descrive solo asset e relazioni (un import, un host), senza un problema."""
    tipo_asset: str
    chiave: str
    motore: str
    regola: str = ""
    titolo: str = ""
    severita: str = "bassa"
    cwe: str = ""
    cve: str = ""
    classe: str = ""
    riga: int = 0
    riga_fine: int = 0
    estratto: str = ""
    sorgente: str = ""                  # dove sta l'estratto, se diverso dall'asset (il manifest di una dipendenza)
    tipo_ricevuta: str = "output_tool"
    confidenza: str = "media"
    origine: str = "osservato"
    metadati: dict = field(default_factory=dict)
    # [((tipo, chiave, metadati), (tipo, chiave, metadati), tipo_arco)]
    relazioni: list = field(default_factory=list)
    finding: dict | None = None         # la voce per il rapporto dello scanner, se c'è


def classe_di(regola: str, cwe: str) -> str:
    """La classe di debolezza con cui si confrontano motori diversi."""
    return _CLASSI_REGOLA.get(regola) or _CLASSI.get(cwe, cwe) or "CWE-710"


# ---------- segreti ----------

_LETTERALE = re.compile(r"(\"\"\"|'''|[\"'`])(?:\\.|(?!\1).)*\1", re.S)
_VALORE = re.compile(r"([=:][ \t]*)(?![=\s])\S.*$")
_QUERY_SEGRETO = re.compile(
    r"([?&](?:token|access_token|api[_-]?key|apikey|password|passwd|pwd|secret|auth|session[_-]?id|sid)=)[^&#\s\"']+",
    re.I,
)
_VALORE_TITOLO = re.compile(
    r"(?i)((?:password|passwd|pwd|secret|token|api[_-]?key|apikey|credential|chiave|segreto)[^:=\n]{0,30}[=:][ \t]*)"
    r"(?!\[nascosto\])\S+"
)


def nascondi_valori(riga: str) -> str:
    """La riga senza nessun valore: spariscono i testi fra virgolette, o quello che segue «=» o «:»; se
    non c'è né l'uno né l'altro, tutta la riga. Per i punti che un motore segnala come credenziali: può
    riconoscere password che le regole di Verice non conoscono."""
    if not riga.strip():
        return riga
    nuova = _LETTERALE.sub(lambda m: m[1] + NASCOSTO + m[1], riga)
    if nuova == riga:
        nuova = _VALORE.sub(lambda m: m[1] + NASCOSTO, riga, count=1)
    return nuova if NASCOSTO in nuova else NASCOSTO


class Mascheratore:
    """Il mascheramento di Verice (`Libreria.maschera` e `maschera_credenziali`) applicato riga per
    riga: alcune regole, come quella dei file .env, valgono solo a inizio testo."""

    def __init__(self, libreria: Libreria | None = None):
        self.libreria = libreria or Libreria(carica_regole())

    def __call__(self, testo, credenziale: bool = False) -> str:
        """Con `credenziale` (il fatto È un segreto) spariscono tutti i valori: vedi `nascondi_valori`."""
        t = _QUERY_SEGRETO.sub(r"\1" + NASCOSTO, maschera_credenziali(self.libreria.maschera(str(testo or ""))))
        righe = [self.libreria.maschera(r) for r in t.split("\n")]
        return "\n".join(nascondi_valori(r) for r in righe) if credenziale else "\n".join(righe)

    def titolo(self, testo, credenziale: bool = False) -> str:
        """Maschera un titolo/messaggio di strumento; per credenziali toglie sia letterali sia valori dopo «:»/«=»."""
        t = self(testo)
        if credenziale:
            t = _LETTERALE.sub(NASCOSTO, t)
            t = _VALORE_TITOLO.sub(r"\1" + NASCOSTO, t)
        return t


def _impronta(*parti) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parti).encode("utf-8", "replace")).hexdigest()


def _peso_motore(m: str) -> tuple:
    return (ORDINE_MOTORI.index(m) if m in ORDINE_MOTORI else len(ORDINE_MOTORI), m)


def _ordine(r: Rilievo) -> tuple:
    return (_peso_motore(r.motore), r.tipo_asset, r.chiave, r.riga, r.riga_fine, r.regola, r.cve, r.sorgente, r.titolo)


# ---------- il grafo ----------

class GrafoFatti:
    """Il grafo su un file SQLite, o in memoria. Si usa con `with`.

    `check_same_thread=False`: lo scheletro legge il vestito a pezzi da thread diversi, uno alla
    volta; non c'è mai accesso contemporaneo."""

    def __init__(self, percorso: str | Path = ":memory:", maschera: Mascheratore | None = None):
        self.maschera = maschera or Mascheratore()
        if str(percorso) != ":memory:":
            percorso = Path(percorso)
            percorso.parent.mkdir(parents=True, exist_ok=True)
            # Il file nasce leggibile solo dall'utente: sqlite3 da solo userebbe la umask.
            os.close(os.open(percorso, os.O_RDWR | os.O_CREAT, 0o600))
        self._connetti(str(percorso))

    def _connetti(self, percorso: str) -> None:
        self.db = sqlite3.connect(percorso, check_same_thread=False)
        try:
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys = ON")
            self.db.executescript(SCHEMA)
            self.db.execute(f"PRAGMA user_version = {VERSIONE_SCHEMA}")
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.chiudi()

    def chiudi(self) -> None:
        self.db.close()

    def riparti_in_memoria(self) -> None:
        """Lascia il file com'è e ricomincia da un grafo vuoto in memoria: per quando il disco non va."""
        self.db.close()
        self._connetti(":memory:")

    # ----- scrittura -----

    def apri_scansione(self, bersaglio: str, ora: datetime | None = None) -> int:
        """Una scansione nuova. Del bersaglio (percorso o testo incollato) resta solo l'impronta."""
        with self.db:
            return self.db.execute("INSERT INTO scansioni (timestamp, target_hash) VALUES (?, ?)", (
                (ora or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
                _impronta(self.maschera(bersaglio)))).lastrowid

    def chiudi_scansione(self, sid: int, motori: list[dict], stato: str = "completa") -> None:
        with self.db:
            self.db.execute("UPDATE scansioni SET motori_usati_json = ?, stato = ? WHERE id = ?",
                            (self._json(motori), stato, sid))

    def _json(self, valore) -> str:
        return json.dumps(self._pulito(valore), ensure_ascii=False, sort_keys=True)

    def _pulito(self, valore):
        if isinstance(valore, str):
            return self.maschera(valore)
        if isinstance(valore, dict):
            return {self.maschera(str(k)): self._pulito(v) for k, v in valore.items()}
        if isinstance(valore, (list, tuple)):
            return [self._pulito(v) for v in valore]
        return valore

    def _asset(self, sid: int, tipo: str, chiave: str, metadati: dict | None = None) -> int:
        chiave = self.maschera(chiave)
        riga = self.db.execute("SELECT id, metadati_json FROM asset WHERE scansione_id = ? AND tipo = ? AND "
                               "chiave_canonica = ?", (sid, tipo, chiave)).fetchone()
        if riga is None:
            return self.db.execute("INSERT INTO asset (scansione_id, tipo, chiave_canonica, metadati_json) "
                                   "VALUES (?, ?, ?, ?)", (sid, tipo, chiave, self._json(metadati or {}))).lastrowid
        if metadati:
            vecchi = json.loads(riga["metadati_json"])
            nuovi = {**metadati, **vecchi}
            if nuovi != vecchi:
                self.db.execute("UPDATE asset SET metadati_json = ? WHERE id = ?", (self._json(nuovi), riga["id"]))
        return riga["id"]

    def _arco(self, sid: int, da: int, a: int, tipo: str) -> None:
        if da != a:
            self.db.execute("INSERT OR IGNORE INTO relazioni (scansione_id, sorgente_id, destinazione_id, tipo_arco) "
                            "VALUES (?, ?, ?, ?)", (sid, da, a, tipo))

    def collega(self, sid: int, da: int, a: int, tipo: str) -> None:
        """Un arco fra due asset già nel grafo (per id)."""
        with self.db:
            self._arco(sid, da, a, tipo)

    def _inserisci_ricevuta(self, fatto: int, r: Rilievo, classe: str) -> None:
        # Qui e non in chi chiama: nessuna ricevuta può arrivare su disco senza passare dalla maschera.
        estratto = self.maschera(r.estratto, credenziale=classe == CLASSE_CREDENZIALI).strip("\n")
        if len(estratto) > MAX_ESTRATTO:
            estratto = estratto[:MAX_ESTRATTO] + "…"
        self.db.execute(
            "INSERT INTO ricevute (fatto_id, tipo, motore, regola_id, percorso_o_sorgente, riga_inizio, riga_fine, "
            "estratto_mascherato, sha256_estratto) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (fatto, r.tipo_ricevuta, r.motore, r.regola, self.maschera(r.sorgente or r.chiave), r.riga,
             max(r.riga, r.riga_fine), estratto, hashlib.sha256(estratto.encode("utf-8", "replace")).hexdigest()))

    def _nuovo_fatto(self, sid: int, asset: int, r: Rilievo, classe: str) -> int:
        titolo = self.maschera.titolo(r.titolo, credenziale=classe == CLASSE_CREDENZIALI and r.motore != "verice")
        base = (r.tipo_asset, self.maschera(r.chiave), classe, r.cve, r.riga, r.sorgente if r.cve else "")
        impronta = _impronta(*base)
        # Due regole dello stesso motore sulla stessa riga e classe sono due problemi: la regola entra
        # nell'impronta solo in quel caso, così quella normale non dipende dal motore che l'ha trovato.
        for aggiunta in ((), (r.motore, r.regola), (r.motore, r.regola, titolo, r.riga_fine)):
            impronta = _impronta(*base, *aggiunta)
            if not self.db.execute("SELECT 1 FROM fatti WHERE scansione_id = ? AND fingerprint = ?",
                                   (sid, impronta)).fetchone():
                break
        return self.db.execute(
            "INSERT INTO fatti (scansione_id, asset_id, origine, motore, regola_id, cwe, cve, classe, severita, titolo, "
            "riga_inizio, riga_fine, confidenza, fingerprint) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (sid, asset, r.origine, r.motore, r.regola, r.cwe or None, r.cve or None, classe, r.severita,
             titolo[:MAX_TITOLO], r.riga, max(r.riga, r.riga_fine), r.confidenza, impronta)).lastrowid

    def registra(self, sid: int, rilievi: list[Rilievo]) -> dict[int, int]:
        """Scrive i rilievi fondendo quelli che più motori danno dello stesso punto.
        Restituisce {posizione nella lista: id del fatto} (non i rilievi senza un problema)."""
        esito: dict[int, int] = {}
        ordinati = sorted(range(len(rilievi)), key=lambda i: (_ordine(rilievi[i]), i))
        per_motore: dict[str, dict] = defaultdict(lambda: defaultdict(list))
        with self.db:
            for i in ordinati:
                r = rilievi[i]
                asset = self._asset(sid, r.tipo_asset, r.chiave, r.metadati)
                for da, a, tipo in r.relazioni:
                    self._arco(sid, self._asset(sid, *da), self._asset(sid, *a), tipo)
                if r.regola:
                    per_motore[r.motore][(asset, classe_di(r.regola, r.classe or r.cwe), r.origine)].append(i)
            for motore in sorted(per_motore, key=_peso_motore):
                for (asset, classe, origine), indici in per_motore[motore].items():
                    self._registra_gruppo(sid, motore, asset, classe, origine, [(i, rilievi[i]) for i in indici], esito)
        return esito

    def _registra_gruppo(self, sid, motore, asset, classe, origine, gruppo, esito) -> None:
        """I rilievi di UN motore su un asset e una classe: prima le ripetizioni dello stesso motore, poi
        gli abbinamenti con i fatti degli altri (dal più vicino, uno a uno), infine i fatti nuovi."""
        presenti = [dict(f) for f in self.db.execute(
            "SELECT id, severita, riga_inizio, riga_fine, cve FROM fatti WHERE asset_id = ? AND classe = ? AND origine = ?",
            (asset, classe, origine))]
        for f in presenti:
            f["ricevute"] = [dict(x) for x in self.db.execute(
                "SELECT motore, regola_id, riga_inizio, riga_fine, percorso_o_sorgente FROM ricevute WHERE fatto_id = ?",
                (f["id"],))]
        propri = {(x["regola_id"], x["riga_inizio"], x["riga_fine"], x["percorso_o_sorgente"], f["cve"] or ""): f["id"]
                  for f in presenti for x in f["ricevute"] if x["motore"] == motore}
        altrui = [f for f in presenti if all(x["motore"] != motore for x in f["ricevute"])]
        coppie = []
        for n, (_, r) in enumerate(gruppo):
            fine = max(r.riga, r.riga_fine)
            for f in altrui:
                if (f["cve"] or "") != r.cve or bool(f["riga_inizio"]) != bool(r.riga):
                    continue
                distanza = max(0, f["riga_inizio"] - fine, r.riga - f["riga_fine"])
                if distanza <= FINESTRA_RIGHE:
                    coppie.append((distanza, abs(f["riga_inizio"] - r.riga), f["riga_inizio"], f["id"], n))
        abbinati, presi = {}, set()
        for _, _, _, fid, n in sorted(coppie):
            if n not in abbinati and fid not in presi:
                abbinati[n] = fid
                presi.add(fid)
        severita = {f["id"]: f["severita"] for f in presenti}
        for n, (i, r) in enumerate(gruppo):
            chiave = (r.regola, r.riga, max(r.riga, r.riga_fine), self.maschera(r.sorgente or r.chiave), r.cve)
            if chiave in propri:                     # lo stesso rilievo due volte (report ripetuto)
                esito[i] = propri[chiave]
                continue
            if n in abbinati:
                fid = abbinati[n]
                peggiore = min(severita[fid], r.severita, key=ORDINE_SEVERITA.__getitem__)
                self.db.execute("UPDATE fatti SET multi_motore = 1, confidenza = 'alta', stato_verifica = 'verificato', "
                                "severita = ? WHERE id = ?", (peggiore, fid))
            else:
                fid = self._nuovo_fatto(sid, asset, r, classe)
            self._inserisci_ricevuta(fid, r, classe)
            propri[chiave] = esito[i] = fid

    def numera(self, sid: int, origini: tuple[str, ...] = ("osservato",)) -> dict[int, str]:
        """Assegna F1, F2… ai fatti delle origini scelte, dal più grave: gli id brevi del rapporto e del digest."""
        segni = ",".join("?" * len(origini))
        fatti = self.db.execute(
            f"SELECT f.id, f.severita, f.riga_inizio, f.regola_id, f.cve, a.chiave_canonica AS asset FROM fatti f "
            f"JOIN asset a ON a.id = f.asset_id WHERE f.scansione_id = ? AND f.origine IN ({segni})",
            (sid, *origini),
        ).fetchall()
        fatti.sort(key=lambda f: (ORDINE_SEVERITA[f["severita"]], f["asset"], f["riga_inizio"], f["regola_id"], f["cve"] or "", f["id"]))
        brevi = {f["id"]: f"F{n}" for n, f in enumerate(fatti, 1)}
        with self.db:
            self.db.executemany("UPDATE fatti SET id_breve = ? WHERE id = ?", [(b, i) for i, b in brevi.items()])
        return brevi

    def aggiungi_catene(self, sid: int, catene: list[dict]) -> None:
        """Le catene del correlatore come fatti «calcolato», nell'ordine dato (C1, C2…). Ogni catena:
        {"tipo", "severita", "titolo", "certezza", "passi", "fatti": [id dei fatti]}."""
        with self.db:
            self.db.execute("DELETE FROM fatti WHERE scansione_id = ? AND motore = ?", (sid, MOTORE_CATENE))
            for n, c in enumerate(catene, 1):
                segni = ",".join("?" * len(c["fatti"]))
                membri = {r["id"]: r for r in self.db.execute(
                    f"SELECT id, asset_id, fingerprint FROM fatti WHERE id IN ({segni})", c["fatti"])}
                primo = membri[c["fatti"][0]]
                cid = self.db.execute(
                    "INSERT INTO fatti (scansione_id, asset_id, id_breve, origine, motore, regola_id, classe, severita, "
                    "titolo, stato_verifica, confidenza, dettagli_json, fingerprint) "
                    "VALUES (?, ?, ?, 'calcolato', ?, ?, '', ?, ?, ?, ?, ?, ?)",
                    (sid, primo["asset_id"], f"C{n}", MOTORE_CATENE, c["tipo"], c["severita"],
                     self.maschera(c["titolo"])[:MAX_TITOLO],
                     "verificato" if c["certezza"] == "verificabile" else "da_rivedere",
                     "alta" if c["certezza"] == "verificabile" else "bassa",
                     self._json({"certezza": c["certezza"], "passi": c["passi"]}),
                     _impronta("catena", c["tipo"], *sorted(m["fingerprint"] for m in membri.values())))).lastrowid
                self.db.executemany("INSERT INTO catene_fatti VALUES (?, ?, ?)",
                                    [(cid, f, p) for p, f in enumerate(c["fatti"])])

    # ----- lettura -----

    def asset(self, sid: int) -> list[dict]:
        return [{"pk": r["id"], "tipo": r["tipo"], "chiave": r["chiave_canonica"], "metadati": json.loads(r["metadati_json"])}
                for r in self.db.execute("SELECT * FROM asset WHERE scansione_id = ? ORDER BY tipo, chiave_canonica", (sid,))]

    def fatti(self, sid: int, origini=("osservato", "proposto_llm")) -> list[dict]:
        """I fatti con le loro ricevute, nell'ordine di `numera` (prima di numerarli: per asset e riga)."""
        segni = ",".join("?" * len(origini))
        ricevute = defaultdict(list)
        for r in self.db.execute(f"SELECT r.* FROM ricevute r JOIN fatti f ON f.id = r.fatto_id WHERE f.scansione_id = ? "
                                 f"AND f.origine IN ({segni}) ORDER BY r.id", (sid, *origini)):
            ricevute[r["fatto_id"]].append({
                "tipo": r["tipo"], "motore": r["motore"], "regola_id": r["regola_id"], "sorgente": r["percorso_o_sorgente"],
                "riga_inizio": r["riga_inizio"], "riga_fine": r["riga_fine"], "estratto": r["estratto_mascherato"],
                "sha256": r["sha256_estratto"]})
        out = []
        for f in self.db.execute(
                f"SELECT f.*, a.tipo AS asset_tipo, a.chiave_canonica AS asset FROM fatti f JOIN asset a ON a.id = f.asset_id "
                f"WHERE f.scansione_id = ? AND f.origine IN ({segni})", (sid, *origini)):
            suoi = ricevute[f["id"]]
            out.append({"pk": f["id"], "id": f["id_breve"], "asset_pk": f["asset_id"], "asset_tipo": f["asset_tipo"],
                        "asset": f["asset"], "origine": f["origine"], "motore": f["motore"],
                        "motori": sorted({r["motore"] for r in suoi} or {f["motore"]}, key=_peso_motore),
                        "regola_id": f["regola_id"], "cwe": f["cwe"], "cve": f["cve"], "classe": f["classe"],
                        "severita": f["severita"], "titolo": f["titolo"], "riga": f["riga_inizio"],
                        "stato_verifica": f["stato_verifica"], "multi_motore": bool(f["multi_motore"]),
                        "confidenza": f["confidenza"], "fingerprint": f["fingerprint"], "ricevute": suoi})
        numero = lambda f: (0, int(f["id"][1:])) if f["id"] else (1, 0)  # noqa: E731
        return sorted(out, key=lambda f: (numero(f), f["asset"], f["riga"], f["regola_id"], f["cve"] or "", f["pk"]))

    def relazioni(self, sid: int) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT s.id AS sorgente_pk, s.chiave_canonica AS sorgente, r.tipo_arco AS arco, d.id AS destinazione_pk, "
            "d.chiave_canonica AS destinazione FROM relazioni r JOIN asset s ON s.id = r.sorgente_id "
            "JOIN asset d ON d.id = r.destinazione_id WHERE r.scansione_id = ? "
            "ORDER BY arco, sorgente, destinazione", (sid,))]

    def catene(self, sid: int) -> list[dict]:
        out = []
        for c in self.db.execute("SELECT * FROM fatti WHERE scansione_id = ? AND motore = ? ORDER BY id", (sid, MOTORE_CATENE)):
            membri = [r[0] for r in self.db.execute(
                "SELECT f.id_breve FROM catene_fatti c JOIN fatti f ON f.id = c.fatto_id WHERE c.catena_id = ? "
                "ORDER BY c.posto", (c["id"],))]
            out.append({"id": c["id_breve"], "origine": c["origine"], "tipo": c["regola_id"], "severita": c["severita"],
                        "titolo": c["titolo"], "fatti": membri, "fingerprint": c["fingerprint"],
                        **json.loads(c["dettagli_json"])})
        return out

    def esporta(self, sid: int) -> dict:
        """Il contenuto di grafo_sicurezza.json. Gli id sono stabili a parità di contenuto."""
        s = self.db.execute("SELECT * FROM scansioni WHERE id = ?", (sid,)).fetchone()
        asset = self.asset(sid)
        nomi = {a["pk"]: f"A{n}" for n, a in enumerate(asset, 1)}
        fatti, ricevute = [], []
        for f in self.fatti(sid):
            suoi = []
            for r in f.pop("ricevute"):
                suoi.append(f"R{len(ricevute) + 1}")
                ricevute.append({"id": suoi[-1], "fatto": f["id"], **r})
            f.pop("pk")
            fatti.append({"asset_id": nomi[f.pop("asset_pk")], **f, "ricevute": suoi})
        return {"strumento": "Verice · Grafo dei fatti di sicurezza", "versione_schema": VERSIONE_SCHEMA,
                "nota": "Gli estratti hanno i segreti nascosti; sha256 è l'impronta dell'estratto così com'è qui.",
                "scansione": {"timestamp": s["timestamp"], "target_hash": s["target_hash"], "stato": s["stato"]},
                "motori": json.loads(s["motori_usati_json"]),
                "asset": [{"id": nomi[a["pk"]], "tipo": a["tipo"], "chiave": a["chiave"], "metadati": a["metadati"]} for a in asset],
                "fatti": fatti, "ricevute": ricevute, "catene": self.catene(sid),
                "relazioni": [{"da": nomi[r["sorgente_pk"]], "a": nomi[r["destinazione_pk"]], "tipo": r["arco"]}
                              for r in self.relazioni(sid)]}
