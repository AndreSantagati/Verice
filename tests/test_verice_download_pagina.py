"""Verice: il download di un modello nella pagina, controlli statici (girano anche senza Chrome).

Il comportamento vero (barra stabile, niente trabocchi, «Installato», etichette compatte) lo provano
i test con Chrome headless in test_verice_pagina_chrome.py; qui le regole che lo rendono possibile.
"""
import re
from pathlib import Path

STATICI = Path(__file__).resolve().parents[1] / "src" / "verice" / "static"
JS = (STATICI / "verice.js").read_text(encoding="utf-8")
CSS = (STATICI / "verice.css").read_text(encoding="utf-8")


def _funzione(nome: str) -> str:
    inizio = JS.index(f"function {nome}(")
    fine = JS.index("\n}\n", inizio)
    return JS[inizio:fine]


def test_gli_eventi_di_avanzamento_non_ridisegnano_la_pagina():
    """Ridisegnare a ogni evento faceva ripartire l'animazione della schermata vuota (sfarfallio)."""
    scarica = _funzione("scaricaModello")
    ramo = scarica[scarica.index('ev.tipo === "progresso"'):scarica.index('["fine", "errore", "annullato"]')]
    assert "programmaAvanzamento()" in ramo
    assert not re.search(r"disegnaAvvio|mostra\(|innerHTML", ramo)
    # l'esito finale ferma l'aggiornamento in sospeso e passa subito
    assert scarica.index("fermaAvanzamento()") < scarica.index('esito.tipo === "fine"')


def test_aggiornamento_sul_posto_ogni_cento_millisecondi_circa():
    passo = int(re.search(r"const PASSO_AVANZAMENTO_MS = (\d+);", JS).group(1))
    assert 50 <= passo <= 250
    aggiorna = _funzione("aggiornaAvanzamento")
    assert "textContent" in aggiorna and "style.width" in aggiorna
    assert "innerHTML" not in aggiorna and "appendChild" not in aggiorna and "append(" not in aggiorna


def _regola(selettore: str) -> str:
    m = re.search(r"(?m)^" + re.escape(selettore) + r"\s*\{([^}]*)\}", CSS)       # la regola a inizio riga
    assert m, selettore
    return m.group(1)


def test_numeri_tabulari_e_testi_lunghi_contenuti():
    assert "tabular-nums" in _regola(".dl-quanto, .dl-perc")
    stato = _regola(".dl-stato")
    for pezzo in ("min-width: 0", "max-width: 100%", "text-overflow: ellipsis", "overflow: hidden"):
        assert pezzo in stato, pezzo
    modello = _regola("#modello")
    for pezzo in ("min-width: 0", "text-overflow: ellipsis", "max-width: min("):
        assert pezzo in modello, pezzo


def test_tendina_tiene_il_tag_intero_nel_valore_e_nel_titolo():
    carica = _funzione("caricaStato")
    assert "modello: mod" in carica                       # il valore porta il tag intero
    assert "o.title = mod" in carica and "etichettaModello(mod" in carica
