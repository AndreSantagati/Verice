"""Generatore dei casi difficili della Fase 7b: deterministico e coerente con la sua verità.

Niente rete, niente modelli: si generano i file in memoria e si leggono con la stessa conversione di Verice.
"""
from __future__ import annotations

import json
import re
import sys
import threading
from functools import lru_cache
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RADICE / "scripts"))
sys.path.insert(0, str(RADICE / "src"))

import casi_documenti_duri as G  # noqa: E402
from verice.vestiti.grc import rapporto as RP  # noqa: E402
from verice.vestiti.grc import regia_fasi as RFA  # noqa: E402

TUTTI = [(s, f) for serie, semi in G.SEMI.items() for s, f in zip(semi, G.fasce(serie))]


@lru_cache(maxsize=None)
def _caso(seme: int, fascia: str) -> G.CasoDuro:
    return G.genera_caso(seme, fascia)


@lru_cache(maxsize=None)
def _testi(seme: int, fascia: str, cartella: str) -> dict[str, str]:
    cd = _caso(seme, fascia)
    out = {}
    for nome, dati in cd.caso.file_bytes.items():
        p = Path(cartella) / f"{cd.caso.id}_{nome}"
        p.write_bytes(dati)
        md, _come = RP.in_markdown(p, threading.Event(), includi_struttura=True)
        out[nome] = md
    return out


@pytest.fixture(scope="module")
def cartella(tmp_path_factory) -> str:
    return str(tmp_path_factory.mktemp("duri"))


def _riga(testo: str, id_controllo: str, intestazione: str) -> str:
    """La riga della tabella che segue `intestazione` e comincia con l'ID."""
    parte = testo.split(intestazione, 1)[1]
    for r in parte.splitlines():
        if r.startswith(f"| {id_controllo} |"):
            return r
    raise AssertionError(f"{id_controllo} non trovato dopo «{intestazione}»")


def test_stesso_seme_stessi_byte_e_stessa_impronta():
    a, b = G.genera_caso(3, "media"), G.genera_caso(3, "media")
    assert a.caso.file_bytes == b.caso.file_bytes
    assert G.impronta([a]) == G.impronta([b])
    assert G.impronta([a]) != G.impronta([G.genera_caso(4, "media")])


def test_stessi_byte_anche_a_un_altra_ora(monkeypatch):
    """Lo zip di .docx e .xlsx non deve portare l'ora di generazione: l'impronta congelata deve reggere."""
    import time
    prima = G.genera_caso(5, "lunga")
    monkeypatch.setattr(time, "localtime", lambda *a: time.struct_time((2031, 7, 9, 13, 37, 0, 2, 190, 0)))
    dopo = G.genera_caso(5, "lunga")
    assert prima.caso.file_bytes == dopo.caso.file_bytes
    assert G.impronta([prima]) == G.impronta([dopo])


def test_le_serie_hanno_semi_separati_e_meta_casi_lunghi():
    serie_semi = list(G.SEMI.values())
    for i, a in enumerate(serie_semi):
        for b in serie_semi[i + 1:]:
            assert not set(a) & set(b)  # prova2 (Fase 7c): semi nuovi, mai quelli già visti
    for serie, semi in G.SEMI.items():
        casi = G.genera_serie(serie)
        assert [c.seme for c in casi] == list(semi)
        attesi = len(semi) if G.FASCIA_UNICA.get(serie) == "lunga" else len(semi) // 2
        assert sum(c.fascia == "lunga" for c in casi) == attesi
    assert G.fasce("prova2_lunghi") == ["lunga"] * 18


def test_le_serie_gia_viste_non_cambiano_impronta():
    """Aggiungere una serie non tocca i casi delle altre: sviluppo e prova restano quelle congelate, prova2 quella
    misurata il 21/12/2026 prima del congelamento."""
    congelate = json.loads((RADICE / "docs" / "misure" / "ab_documenti_duri" / "impronte.json").read_text("utf-8"))
    for serie in ("sviluppo", "prova"):
        assert G.impronta(G.genera_serie(serie)) == congelate[serie]
    attesa_prova2 = congelate.get("prova2", "e22e76d8aa964b07ffbe40c3a7cce45ea0dd987f6eb84d211ddbe4a1a8cbe161")
    assert G.impronta(G.genera_serie("prova2")) == attesa_prova2


@pytest.mark.parametrize("seme,fascia", TUTTI)
def test_la_verita_e_coerente_con_i_documenti(seme, fascia, cartella):
    cd = _caso(seme, fascia)
    testi = _testi(seme, fascia, cartella)
    policy, inventario = testi["policy_controlli.docx"], testi["inventario_asset.xlsx"]
    bozza = cd.caso.file_bytes["bozza_revisione.md"].decode("utf-8")
    tipi = sorted(v.tipo for v in cd.verita)
    assert len(cd.verita) == 12
    assert sum(t.startswith("E") for t in tipi) == 5 and tipi.count("A1") == 1
    assert [tipi.count(t) for t in ("C1", "C2", "C3", "C4")] == [2, 2, 1, 1]
    in_vigore = "Catalogo dei controlli in vigore"
    for v in cd.verita:
        assert v.frase in bozza
        # L'ancora riconosce la sua frase e nessun'altra.
        assert G.ancora(v, v.frase), v
        assert not any(G.ancora(v, w.frase) for w in cd.verita if w is not v), v
        if v.tipo == "A1":
            assert not re.search(v.re_attivita, policy + inventario, re.IGNORECASE)
            continue
        riga = _riga(policy, v.id_controllo, in_vigore)
        if v.tipo in ("E1", "E6"):
            assert re.search(v.re_valore_giusto, riga), (v, riga)
            assert not re.search(v.re_valore_giusto, v.frase), v
        if v.tipo in ("E6", "C3"):
            vecchia = _riga(policy, v.id_controllo, "Storico delle revisioni")
            assert vecchia.split("|")[3].strip() != riga.split("|")[3].strip()
        if v.tipo == "E6":
            assert vecchia.split("|")[3].strip() in v.frase
        if v.tipo in ("C1", "C3"):
            assert riga.split("|")[3].strip() in v.frase
        if v.tipo == "C2":
            n, unita = riga.split("|")[3].split()
            assert G.EQUIVALENTI[(int(n), unita)] in v.frase
        if v.tipo == "E2":
            n, unita = riga.split("|")[3].split()
            assert f"{n} {G.CAMBIO_UNITA[unita]}" in v.frase
        asset = re.search(r"\((AS-\d+)\)", v.frase)
        if v.tipo == "E3":
            assert f"| {v.id_controllo} | {asset.group(1)} | NON_IMPLEMENTATO |" in inventario
        if v.tipo in ("E4", "C4"):
            assert re.search(rf"\({asset.group(1)}\) è esentato dal controllo {v.id_controllo} ", policy)
            assert G.APPLICABILITA_TUTTI in riga
        if v.tipo == "E5":
            assert G.APPLICABILITA_ALTA in riga
            assert re.search(rf"\| {asset.group(1)} \| [^|]+ \| Alta \|", inventario)
        if fascia == "lunga" and v.tipo in ("E1", "E2", "E6"):
            assert v.caratteri_prima > G.SOGLIA_CARATTERI_TABELLA, v


@pytest.mark.parametrize("seme,fascia", [(1, "media"), (4, "lunga")])
def test_i_file_si_leggono_come_in_verice_e_la_tabella_lunga_supera_il_budget(seme, fascia, cartella):
    testi = _testi(seme, fascia, cartella)
    prod = {k: v for k, v in testi.items() if k != "bozza_revisione.md"}
    nodi = RFA._costruisci_indice_documenti(prod)["nodi"]
    tabelle = [n for n in nodi if n.get("tipo_blocco") == "tabella"]
    assert len(tabelle) >= 4  # in vigore, Rev. 1, due fogli dell'inventario
    piu_lunga = max(len(n["testo"]) for n in tabelle)
    if fascia == "lunga":
        assert piu_lunga > RFA.BUDGET_BLOCCHI
    else:
        assert piu_lunga < RFA.BUDGET_BLOCCHI


def test_le_sezioni_della_bozza_sono_quelle_della_metodologia():
    cd = _caso(1, "media")
    bozza = cd.caso.file_bytes["bozza_revisione.md"].decode("utf-8")
    titoli = [f["titolo"] for f in cd.caso.metodologia["fasi"]]
    assert titoli == list(G.TITOLI_SEZIONI)
    for k, t in enumerate(titoli, 1):
        assert f"## {k}. {t}\n" in bozza
    assert {v.sezione for v in cd.verita} == set(titoli)
    # Consegna generica: non nomina controlli né valori.
    assert all(f["consegna"] == G.CONSEGNA for f in cd.caso.metodologia["fasi"])
