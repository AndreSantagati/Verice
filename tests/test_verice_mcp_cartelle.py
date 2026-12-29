"""Un client MCP legge solo le cartelle che ha scelto l'utente: collegate in Verice o indicate all'avvio."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from verice import __main__ as avvio
from verice import mcp_server, server


@pytest.fixture
def mondo(tmp_path):
    for nome in ("privata", "lavoro/audit", "lavoro-segreto"):
        (tmp_path / nome).mkdir(parents=True)
        (tmp_path / nome / "nota.md").write_text(f"Control CT-01: {nome} text.", encoding="utf-8")
    return tmp_path


def _mcp(mondo, *permesse):
    kw = {"allowed_folders": [str(p) for p in permesse]} if permesse else {}
    return mcp_server.VericeMCPDispatcher(mondo / "dati", **kw)


def _compila(mcp, **arg):
    r = mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "verice_compile_folder", "arguments": arg}})["result"]
    return r["isError"], r["structuredContent"]


def _rifiutata(esito):
    errore, corpo = esito
    return errore and corpo["error"] == "FolderNotAllowedError"


def test_senza_permesso_nessuna_cartella_e_nessun_progetto(mondo):
    mcp = _mcp(mondo)
    assert _rifiutata(_compila(mcp, folder_path=str(mondo / "privata")))
    assert mcp.progetti.elenco() == []


def test_il_rifiuto_non_dice_se_la_cartella_esiste(mondo):
    mcp = _mcp(mondo, mondo / "lavoro")
    testi = [_compila(mcp, folder_path=str(mondo / n))[1]["detail"].replace(n, "X") for n in ("privata", "inesistente")]
    assert testi[0] == testi[1]


def test_una_cartella_collegata_dall_utente_si_ricompila(mondo):
    mcp = _mcp(mondo)
    pid = mcp.progetti.crea("Mio", "", str(mondo / "privata"))["id"]
    for arg in ({"folder_path": str(mondo / "privata")}, {"project_id": pid},
                {"project_id": pid, "folder_path": str(mondo / "privata")}):
        errore, corpo = _compila(mcp, **arg)
        assert not errore and corpo["project_id"] == pid and corpo["summary"]["documents"] == 1
    assert len(mcp.progetti.elenco()) == 1


def test_un_client_non_sposta_la_cartella_di_un_progetto(mondo):
    """Nemmeno verso una cartella permessa: l'analista si troverebbe altri documenti nel suo progetto."""
    mcp = _mcp(mondo, mondo / "lavoro")
    con = mcp.progetti.crea("Con", "", str(mondo / "privata"))["id"]
    senza = mcp.progetti.crea("Senza", "")["id"]
    for pid in (con, senza):
        prima = mcp.progetti.leggi(pid).get("cartella_locale")
        assert _rifiutata(_compila(mcp, project_id=pid, folder_path=str(mondo / "lavoro" / "audit")))
        assert mcp.progetti.leggi(pid).get("cartella_locale") == prima


def test_dentro_la_cartella_permessa_si_fuori_no(mondo):
    mcp = _mcp(mondo, mondo / "lavoro")
    errore, corpo = _compila(mcp, folder_path=str(mondo / "lavoro" / "audit"))
    assert not errore and corpo["summary"]["documents"] == 1
    assert _compila(mcp, folder_path=str(mondo / "lavoro" / "audit"))[1]["project_id"] == corpo["project_id"]
    assert not _compila(mcp, folder_path=str(mondo / "lavoro"))[0]
    for fuori in (mondo / "lavoro-segreto", mondo / "lavoro" / ".." / "privata", mondo, mondo / "lavoro" / "audit" / ".." / ".."):
        assert _rifiutata(_compila(mcp, folder_path=str(fuori))), fuori


def test_un_collegamento_non_porta_fuori(mondo):
    (mondo / "privata" / "dentro").mkdir()
    ponte = mondo / "lavoro" / "ponte"
    if os.name == "nt":     # le giunzioni non chiedono privilegi
        subprocess.run(["cmd", "/c", "mklink", "/J", str(ponte), str(mondo / "privata")], check=True, capture_output=True)
    else:
        ponte.symlink_to(mondo / "privata", target_is_directory=True)
    mcp = _mcp(mondo, mondo / "lavoro")
    for p in (ponte, ponte / "dentro"):
        assert _compila(mcp, folder_path=str(p))[0], p
    assert mcp.progetti.elenco() == []


@pytest.mark.parametrize("percorso", [r"\\server.invalid\share", "//server.invalid/share", r"\\?\UNC\server.invalid\share"])
def test_un_percorso_di_rete_si_rifiuta_senza_toccarlo(mondo, monkeypatch, percorso):
    """Su Windows il solo contatto manda le credenziali dell'utente al server indicato."""
    mcp = _mcp(mondo, mondo / "lavoro")
    toccati = []
    vero = Path.resolve

    def spia(self, *a, **k):
        toccati.append(str(self))
        return vero(self, *a, **k)

    monkeypatch.setattr(Path, "resolve", spia)
    assert _compila(mcp, folder_path=percorso)[0]
    assert not [t for t in toccati if "server.invalid" in t]


def test_dalla_porta_http_valgono_solo_le_cartelle_collegate(mondo):
    app = server.crea_app(mondo / "dati", scopri_motori=list, docker=False)
    client = TestClient(app, base_url="http://127.0.0.1", headers={"X-Verice": "1"})

    def chiama():
        return client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "verice_compile_folder", "arguments": {"folder_path": str(mondo / "privata")}}}).json()["result"]

    assert chiama()["structuredContent"]["error"] == "FolderNotAllowedError"
    client.post("/api/progetti", json={"nome": "Mio", "cartella_locale": str(mondo / "privata")})
    assert chiama()["isError"] is False


def test_dalla_riga_di_comando(mondo, monkeypatch, capsys):
    monkeypatch.setenv("VERICE_DATI", str(mondo / "dati"))
    richiesta = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "verice_compile_folder", "arguments": {"folder_path": str(mondo / "lavoro" / "audit")}}}).encode() + b"\n"

    class Flusso:
        def __init__(self, dati=b""):
            self.buffer = io.BytesIO(dati)

    def esegui(main, *arg):
        with monkeypatch.context() as m:
            uscita = Flusso()
            m.setattr(sys, "stdin", Flusso(richiesta))
            m.setattr(sys, "stdout", uscita)
            assert main(list(arg)) == 0
            return json.loads(uscita.buffer.getvalue())["result"]["isError"]

    for main, base in ((avvio.main, ["--mcp"]), (mcp_server.main, ["--data-dir", str(mondo / "dati2")])):
        assert esegui(main, *base) is True
        assert esegui(main, *base, "--allow-folder", str(mondo / "privata"), "--allow-folder", str(mondo / "lavoro")) is False
        with pytest.raises(SystemExit):     # cartella sbagliata: si dice subito, non si parte senza permesso
            main([*base, "--allow-folder", str(mondo / "inesistente")])
    with pytest.raises(SystemExit):         # senza --mcp non avrebbe effetto
        avvio.main(["--allow-folder", str(mondo / "lavoro")])
