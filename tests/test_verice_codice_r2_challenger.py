"""Test di regressione adversarial (Gate 2 Challenger) per bug riproducibili su R2.

Verifica:
1. `repo.applica_modifiche`: il fallback Tier 4 (`_applica_trimmed_univoco`) non deve
   aggirare il controllo sui conflitti tab/spazi né corrompere l'indentazione a tab/spazi.
2. `codice._estrai_test_doctest`: esempi doctest con definizione helper (`>>> def ...`)
   non devono generare test `unittest` rotti che falliscono con `NameError`.
"""
from verice.vestiti.codice import codice
from verice.vestiti.codice import repo as R
from verice.vestiti.codice import sandbox


def test_applica_modifiche_rifiuta_conflitto_tab_spazi_anche_su_fallback_trimmed():
    # Caso A: file indentato a spazi, blocco CERCA/SOSTITUISCI indentato a tab
    sorg_spazi = {"a.py": "def f():\n    x = 1\n    return x\n"}
    mods_tab, _ = R.estrai_modifiche(
        "<<<<<<< CERCA file=a.py\n\tx = 1\n\treturn x\n=======\n\tx = 2\n\treturn x\n>>>>>>> SOSTITUISCI\n"
    )
    nuovi_a = R.applica_modifiche(mods_tab, sorg_spazi)
    assert nuovi_a == {}, f"Un blocco a tab non deve applicarsi su file a spazi: {nuovi_a!r}"
    assert "tab/spazi" in mods_tab[0].esito.lower() or "non si trovano" in mods_tab[0].esito.lower()

    # Caso B: file indentato a tab con riga vuota interna, blocco CERCA/SOSTITUISCI a spazi
    sorg_tab = {"b.py": "def f():\n\tx = 1\n\n\treturn x\n"}
    mods_spazi, _ = R.estrai_modifiche(
        "<<<<<<< CERCA file=b.py\n    x = 1\n    return x\n=======\n    x = 2\n    return x\n>>>>>>> SOSTITUISCI\n"
    )
    nuovi_b = R.applica_modifiche(mods_spazi, sorg_tab)
    assert nuovi_b == {}, f"Un blocco a spazi non deve sovrascrivere file a tab: {nuovi_b!r}"
    assert "tab/spazi" in mods_spazi[0].esito.lower() or "non si trovano" in mods_spazi[0].esito.lower()


def test_estrai_test_doctest_non_genera_nameerror_con_helper_def_in_setup():
    richiesta = (
        "Implementa `f(x)` che restituisce `x + 1`:\n"
        ">>> def helper(v):\n"
        "...     return v + 1\n"
        ">>> f(helper(2))\n"
        "4\n"
    )
    mod_doctest = codice._estrai_test_doctest(richiesta)
    if mod_doctest is None:
        return  # Scartare in modo fail-open l'esempio non autoreggente è valido.

    sol = "def f(x):\n    return x + 1\n"
    esito = sandbox.esegui_test_locale(
        {"soluzione.py": sol, "test_doctest_verice.py": mod_doctest},
        ["test_doctest_verice"],
        timeout=10,
    )
    assert esito["stato"] == "completato"
    assert esito["passati"] == esito["totale"] and esito["totale"] >= 1, esito
