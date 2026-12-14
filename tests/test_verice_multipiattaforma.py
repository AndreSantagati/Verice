"""
Verice su macOS (Apple Silicon e Intel), Linux (NVIDIA, AMD, solo CPU) e Windows.

Tutto simulato: le sonde (`hardware._esegui`, `hardware._leggi`, `platform`) restituiscono
quello che direbbero sysctl, launchctl, nvidia-smi, rocm-smi, systemctl e /proc su ciascun
sistema. Così gli esiti sono gli stessi sul PC Windows e sul Mac, senza rete né Ollama.
Le uscite simulate sono scritte sul formato documentato dei comandi, non registrate da una
macchina vera: le prove sui computer veri si fanno a mano.
"""
import functools
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from verice import __main__ as avvio
from verice import hardware as H
from verice.vestiti.codice import codice as C
from verice.vestiti.vuln_scanner import motore_scan as MS

RADICE = Path(__file__).resolve().parents[1]
GIB = 2 ** 30
MODELLI = [{"nome": t, "dimensione": v["byte"], "info": v["info"]} for t, v in H.CATALOGO_DOWNLOAD.items()]
VARIABILI = ("OLLAMA_FLASH_ATTENTION", "OLLAMA_KV_CACHE_TYPE")


# ---------- simulatori ----------

def _simula(monkeypatch, sistema, machine, comandi=None, file=None, release="25.0.0"):
    """Simula un sistema: `comandi` = {"sysctl -n hw.memsize": "…"}, `file` = {"/proc/meminfo": "…"}.
    Restituisce la lista dei comandi chiesti, per controllare che cosa è stato interrogato."""
    comandi, file, chiesti = comandi or {}, file or {}, []

    def esegui(comando, timeout=4.0):
        chiesti.append(" ".join(comando))
        return comandi.get(" ".join(comando), "")

    leggi_vero = H._leggi
    monkeypatch.setattr(H, "_esegui", esegui)
    monkeypatch.setattr(H, "_leggi", lambda p: file[str(p)] if str(p) in file else leggi_vero(p))
    monkeypatch.setattr(H.platform, "system", lambda: sistema)
    monkeypatch.setattr(H.platform, "machine", lambda: machine)
    monkeypatch.setattr(H.platform, "release", lambda: release)
    monkeypatch.setattr(H.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(500 * GIB, 300 * GIB, 200 * GIB))
    for v in VARIABILI:
        monkeypatch.delenv(v, raising=False)
    return chiesti


def _mac(monkeypatch, ram_gb, chip="Apple M5 Pro", machine="arm64", limite_mb="0", extra=None):
    comandi = {"sysctl -n hw.memsize": str(ram_gb * GIB), "sysctl -n machdep.cpu.brand_string": chip,
               "sysctl -n hw.optional.arm64": "1" if chip.startswith("Apple") else "",
               "sysctl -n iogpu.wired_limit_mb": limite_mb, **(extra or {})}
    return _simula(monkeypatch, "Darwin", machine, comandi)


MEMINFO_16 = "MemTotal:       16303844 kB\nMemFree:         2000000 kB\nMemAvailable:   11534336 kB\n"
MEMINFO_32 = "MemTotal:       32767848 kB\nMemFree:         9000000 kB\nMemAvailable:   25165824 kB\n"
CPUINFO_X86 = "processor\t: 0\nvendor_id\t: AuthenticAMD\nmodel name\t: AMD Ryzen 7 7700X 8-Core Processor\n"
CPUINFO_ARM = "processor\t: 0\nBogoMIPS\t: 108.00\nFeatures\t: fp asimd\n\nRevision\t: d04170\nModel\t\t: Raspberry Pi 5 Model B Rev 1.0\n"


def _linux(monkeypatch, tmp_path, meminfo=MEMINFO_32, cpuinfo=CPUINFO_X86, comandi=None, machine="x86_64"):
    """Linux con sysfs finto in tmp_path/drm (vuoto: nessuna AMD, salvo che il test lo riempia)."""
    drm = tmp_path / "drm"
    drm.mkdir(exist_ok=True)
    chiesti = _simula(monkeypatch, "Linux", machine, comandi,
                      {"/proc/meminfo": meminfo, "/proc/cpuinfo": cpuinfo}, release="6.8.0")
    monkeypatch.setattr(H, "_gpu_amd_linux", functools.partial(H._gpu_amd_linux, radice=drm))
    return drm, chiesti


def _vram_amd(drm, scheda, totale, usata, nome=None):
    d = drm / scheda / "device"
    d.mkdir(parents=True)
    (d / "mem_info_vram_total").write_text(f"{totale}\n")
    (d / "mem_info_vram_used").write_text(f"{usata}\n")
    if nome:
        (d / "product_name").write_text(nome + "\n")


# ---------- macOS Apple Silicon ----------

def test_mac_m5_pro_24gb_memoria_unificata_t3_e_26b_sulla_gpu(monkeypatch):
    _mac(monkeypatch, 24)
    hw = H.rileva()
    assert hw["sistema"] == "Darwin" and hw["architettura"] == "arm64"
    assert hw["cpu"] == "Apple M5 Pro" and hw["ram_gib"] == pytest.approx(24.0)
    assert hw["memoria_unificata"] is True and hw["acceleratore"] == "Metal"
    # limite di default stimato: 2/3 di 24 GiB (vedi budget_unificata)
    assert hw["memoria_gpu_gib"] == pytest.approx(16.08, abs=0.01)
    assert "default" in hw["memoria_gpu_fonte"]
    assert [g["fonte"] for g in hw["gpu"]] == ["sysctl"] and "Metal" in hw["gpu"][0]["nome"]
    assert H.fascia(hw)["codice"] == "T3"
    md = H.modello_da_scaricare(hw, [])
    assert md["modello"] == "gemma4:26b-a4b-it-qat" and md["dove"] == "gpu"
    compiti = {c["compito"]: c for c in H.consiglia(hw, MODELLI)["compiti"]}
    # Profili dell'11/12: il 26B apre il rapporto; chat al 12b; nel codice devstral a 16k f16
    # (~16,9 GiB) supera i 16,1 concessi a Metal, quindi vince qwen3.5:9b, tutto in GPU.
    assert {k: compiti[k]["modello"] for k in ("chat", "codice", "rapporto")} == {
        "chat": "gemma4:12b", "codice": "qwen3.5:9b", "rapporto": "gemma4:26b-a4b-it-qat"}
    assert all(c["dove"] == "gpu" for c in compiti.values())


def test_mac_24gb_suggerisce_q8_0_con_i_comandi_launchctl(monkeypatch):
    _mac(monkeypatch, 24)
    hw = H.rileva()
    s = H.consiglia(hw, MODELLI)["suggerimento_kv"]
    assert s is not None and s["misti"]          # devstral 24B a 32k supera i ~16 GiB di Metal
    assert s["comandi"]["sistema"] == "Darwin"
    codici = "\n".join(p["codice"] for p in s["comandi"]["passi"])
    assert "launchctl setenv OLLAMA_FLASH_ATTENTION 1" in codici
    assert "launchctl setenv OLLAMA_KV_CACHE_TYPE q8_0" in codici
    assert "setx" not in codici and "systemctl" not in codici


def test_mac_kv_q8_0_letta_da_launchctl(monkeypatch):
    chiesti = _mac(monkeypatch, 24, extra={"launchctl getenv OLLAMA_FLASH_ATTENTION": "1\n",
                                           "launchctl getenv OLLAMA_KV_CACHE_TYPE": "q8_0\n"})
    kv = H.kv_rilevata()
    assert kv["tipo"] == "q8_0" and kv["flash_attention"] is True
    assert "launchctl" in kv["fonte"]
    assert "launchctl getenv OLLAMA_KV_CACHE_TYPE" in chiesti
    # con q8_0 attiva il pannello non suggerisce più nulla
    assert H.consiglia(H.rileva(), MODELLI, kv_type=kv["tipo"])["suggerimento_kv"] is None


def test_mac_configurazione_del_demone_vince_tutta(monkeypatch):
    """Il demone di Ollama legge launchctl, non il terminale di Verice: niente combinazioni miste
    (prima: FLASH da launchctl e tipo dal terminale, una configurazione che nessun processo vede)."""
    _mac(monkeypatch, 24, extra={"launchctl getenv OLLAMA_FLASH_ATTENTION": "1",
                                 "launchctl getenv OLLAMA_KV_CACHE_TYPE": "q8_0"})
    monkeypatch.setenv("OLLAMA_KV_CACHE_TYPE", "q4_0")
    kv = H.kv_rilevata()
    assert kv["tipo"] == "q8_0" and "launchctl" in kv["fonte"]


def test_mac_solo_flash_da_launchctl_non_prende_il_tipo_dal_terminale(monkeypatch):
    _mac(monkeypatch, 24, extra={"launchctl getenv OLLAMA_FLASH_ATTENTION": "1"})
    monkeypatch.setenv("OLLAMA_KV_CACHE_TYPE", "q4_0")
    kv = H.kv_rilevata()
    assert kv["tipo"] == "f16" and kv["flash_attention"] is True and "launchctl" in kv["fonte"]


def test_mac_senza_launchctl_valgono_le_variabili_di_studio(monkeypatch):
    _mac(monkeypatch, 24)
    monkeypatch.setenv("OLLAMA_FLASH_ATTENTION", "1")
    monkeypatch.setenv("OLLAMA_KV_CACHE_TYPE", "q4_0")
    kv = H.kv_rilevata()
    assert kv["tipo"] == "q4_0" and kv["fonte"] == "variabili d'ambiente"


def test_mac_16gb_t2_e_12b(monkeypatch):
    _mac(monkeypatch, 16, chip="Apple M2")
    hw = H.rileva()
    assert hw["memoria_gpu_gib"] == pytest.approx(10.72, abs=0.01)
    assert H.fascia(hw)["codice"] == "T2"
    md = H.modello_da_scaricare(hw, [])
    assert md["modello"] == "gemma4:12b" and md["dove"] == "gpu"


def test_mac_8gb_propone_un_modello_che_entra(monkeypatch):
    _mac(monkeypatch, 8, chip="Apple M1")
    hw = H.rileva()
    assert hw["memoria_gpu_gib"] == pytest.approx(5.36, abs=0.01)
    assert H.fascia(hw)["codice"] == "T0"
    md = H.modello_da_scaricare(hw, [])
    # l'e4b (≈7,8 GiB a 8k) non entra in ~5,4 GiB: si propone il 4b, che entra
    assert md["modello"] == "qwen3.5:4b" and md["dove"] == "gpu"
    assert H.adattamento(H.memoria_modello("gemma4:e4b", H.CATALOGO_DOWNLOAD["gemma4:e4b"]["byte"],
                                           H.CATALOGO_DOWNLOAD["gemma4:e4b"]["info"], 8192)[0], hw)["dove"] == "non_entra"


@pytest.mark.parametrize("limite_mb, attesa_gib, dove_26b", [
    ("20480", 20.0, "gpu"),          # tetto alzato a mano: il 26B entra anche a 32k
    ("12288", 12.0, "mista"),        # tetto abbassato: il 26B gira in parte sulla CPU
    ("40000", 24.0, "gpu"),          # un tetto oltre la RAM non vale più della RAM
])
def test_mac_iogpu_wired_limit_mb_personalizzato(monkeypatch, limite_mb, attesa_gib, dove_26b):
    _mac(monkeypatch, 24, limite_mb=limite_mb)
    hw = H.rileva()
    assert hw["memoria_gpu_gib"] == pytest.approx(attesa_gib)
    assert "iogpu.wired_limit_mb" in hw["memoria_gpu_fonte"]
    voce = H.CATALOGO_DOWNLOAD["gemma4:26b-a4b-it-qat"]
    mem, _ = H.memoria_modello("gemma4:26b-a4b-it-qat", voce["byte"], voce["info"], 32768)
    assert H.adattamento(mem, hw)["dove"] == dove_26b
    assert H.fascia(hw)["codice"] == "T3"


def test_mac_iogpu_chiave_vecchia_prima_di_macos_14(monkeypatch):
    _mac(monkeypatch, 32, limite_mb="", extra={"sysctl -n debug.iogpu.wired_limit": "28672"})
    assert H.rileva()["memoria_gpu_gib"] == pytest.approx(28.0)


def test_mac_python_sotto_rosetta_resta_apple_silicon(monkeypatch):
    _mac(monkeypatch, 24, machine="x86_64")
    hw = H.rileva()
    assert hw["memoria_unificata"] is True and hw["architettura"] == "arm64"
    assert H.fascia(hw)["codice"] == "T3"


def test_mac_intel_resta_sulla_cpu(monkeypatch):
    chiesti = _mac(monkeypatch, 16, chip="Intel(R) Core(TM) i7-9750H CPU @ 2.60GHz", machine="x86_64")
    hw = H.rileva()
    assert hw["memoria_unificata"] is False and hw["gpu"] == [] and "acceleratore" not in hw
    assert H.fascia(hw)["codice"] == "T1"
    assert not any(c.startswith("nvidia-smi") for c in chiesti)


def test_sysctl_trovato_anche_fuori_dal_path(monkeypatch):
    """.command dal Finder: PATH senza /usr/sbin. sysctl va cercato nel percorso standard."""
    monkeypatch.setattr(H.shutil, "which", lambda nome: None)
    monkeypatch.setattr(H.os.path, "isfile", lambda p: p == "/usr/sbin/sysctl")
    chiamate = []

    def run(argomenti, **kw):
        chiamate.append(argomenti)
        return subprocess.CompletedProcess(argomenti, 0, stdout=str(24 * GIB) + "\n", stderr="")

    monkeypatch.setattr(H.subprocess, "run", run)
    assert H._sysctl("hw.memsize") == str(24 * GIB)
    assert chiamate == [["/usr/sbin/sysctl", "-n", "hw.memsize"]]


def test_comando_assente_o_lento_non_blocca(monkeypatch):
    monkeypatch.setattr(H, "_eseguibile", lambda nome: "/usr/sbin/sysctl")

    def lento(*a, **kw):
        raise subprocess.TimeoutExpired(a[0], kw.get("timeout"))

    monkeypatch.setattr(H.subprocess, "run", lento)
    assert H._sysctl("hw.memsize") == ""
    monkeypatch.setattr(H, "_eseguibile", lambda nome: None)
    assert H._esegui(["launchctl", "getenv", "X"]) == ""


# ---------- Linux ----------

def test_linux_nvidia(monkeypatch, tmp_path):
    _, chiesti = _linux(monkeypatch, tmp_path, comandi={
        "nvidia-smi --query-gpu=name,memory.total,memory.free --format=csv,noheader,nounits":
            "NVIDIA GeForce RTX 4090, 24564, 23900\n"})
    hw = H.rileva()
    assert hw["cpu"] == "AMD Ryzen 7 7700X 8-Core Processor"
    assert hw["ram_gib"] == pytest.approx(31.25, abs=0.01)
    assert hw["ram_libera_gib"] == pytest.approx(24.0, abs=0.01)
    assert hw["memoria_unificata"] is False
    assert [g["fonte"] for g in hw["gpu"]] == ["nvidia-smi"]
    assert H.fascia(hw)["codice"] == "T3"
    assert H.modello_da_scaricare(hw, [])["modello"] == "gemma4:26b-a4b-it-qat"
    assert not any(c.startswith(("sysctl", "launchctl")) for c in chiesti)


def test_linux_amd_da_sysfs(monkeypatch, tmp_path):
    drm, _ = _linux(monkeypatch, tmp_path)
    _vram_amd(drm, "card0", 16 * GIB, 1 * GIB, "AMD Radeon RX 7800 XT")
    _vram_amd(drm, "card1", 512 * 2 ** 20, 100 * 2 ** 20)        # integrata: sotto la soglia
    hw = H.rileva()
    amd = [g for g in hw["gpu"] if g["fonte"] == "sysfs"]
    assert [g["nome"] for g in amd] == ["AMD Radeon RX 7800 XT", "GPU AMD (amdgpu)"]
    assert amd[0]["vram_gib"] == pytest.approx(16.0) and amd[0]["vram_libera_gib"] == pytest.approx(15.0)
    assert H.gpu_dedicata(hw)["nome"] == "AMD Radeon RX 7800 XT"
    assert H.fascia(hw)["codice"] == "T3"


def test_linux_amd_da_rocm_smi_se_sysfs_tace(monkeypatch, tmp_path):
    json_rocm = ('{"card0": {"VRAM Total Memory (B)": "8573157376", "VRAM Total Used Memory (B)": "536870912"}}')
    _linux(monkeypatch, tmp_path, comandi={"rocm-smi --showmeminfo vram --json": json_rocm})
    hw = H.rileva()
    assert [(g["nome"], g["fonte"]) for g in hw["gpu"]] == [("GPU AMD (card0)", "rocm-smi")]
    assert H.fascia(hw)["codice"] == "T2"


@pytest.mark.parametrize("testo", ["", "non json", "[]", '{"card0": "x"}', '{"card0": {"VRAM Total Memory (B)": "?"}}'])
def test_rocm_smi_illeggibile_non_rompe(testo):
    assert H._gpu_rocm_smi(testo) == []


def test_linux_sysfs_illeggibile_non_rompe(monkeypatch, tmp_path):
    drm, _ = _linux(monkeypatch, tmp_path)
    d = drm / "card0" / "device"
    d.mkdir(parents=True)
    (d / "mem_info_vram_total").write_text("boh\n")
    assert H.rileva()["gpu"] == []


def test_linux_solo_cpu_da_proc_meminfo(monkeypatch, tmp_path):
    _, chiesti = _linux(monkeypatch, tmp_path, meminfo=MEMINFO_16)
    hw = H.rileva()
    assert hw["ram_gib"] == pytest.approx(15.55, abs=0.01)
    assert hw["ram_libera_gib"] == pytest.approx(11.0, abs=0.01)
    assert hw["gpu"] == [] and hw["thread"] == os.cpu_count()
    assert H.fascia(hw)["codice"] == "T1"
    md = H.modello_da_scaricare(hw, [])
    assert md["modello"] == "gemma4:e4b" and md["dove"] == "cpu"
    assert any(c.startswith("nvidia-smi") for c in chiesti)       # cercata, non trovata


def test_linux_arm_nome_cpu_da_model(monkeypatch, tmp_path):
    _linux(monkeypatch, tmp_path, meminfo=MEMINFO_16, cpuinfo=CPUINFO_ARM, machine="aarch64")
    hw = H.rileva()
    assert hw["cpu"] == "Raspberry Pi 5 Model B Rev 1.0" and hw["architettura"] == "aarch64"


def test_linux_proc_illeggibile_lascia_campi_vuoti(monkeypatch, tmp_path):
    _linux(monkeypatch, tmp_path, meminfo="", cpuinfo="")
    hw = H.rileva()
    assert hw["ram_gib"] is None and hw["cpu"]          # nome dal modulo platform


def test_linux_kv_dal_servizio_systemd(monkeypatch, tmp_path):
    _linux(monkeypatch, tmp_path, comandi={"systemctl show ollama --property=Environment":
                                           'Environment=OLLAMA_HOST=0.0.0.0 "OLLAMA_FLASH_ATTENTION=1" '
                                           'OLLAMA_KV_CACHE_TYPE=q8_0\n'})
    kv = H.kv_rilevata()
    assert kv["tipo"] == "q8_0" and "systemd" in kv["fonte"]


@pytest.mark.parametrize("testo, atteso", [
    ("Environment=\n", {}),
    ("", {}),
    ('Environment="OLLAMA_KV_CACHE_TYPE=q8_0" PATH=/usr/bin\n', {"OLLAMA_KV_CACHE_TYPE": "q8_0"}),
    ('Environment="non chiusa\n', {}),
])
def test_env_systemd(testo, atteso):
    assert H._env_systemd(testo) == atteso


def test_env_systemd_un_apostrofo_in_un_altra_variabile_non_perde_le_chiavi():
    riga = ('Environment=PS1=it\'s "OLLAMA_KV_CACHE_TYPE=q8_0" OLLAMA_FLASH_ATTENTION=1 '
            'NOTA="virgolette non chiuse\n')
    assert H._env_systemd(riga) == {"OLLAMA_KV_CACHE_TYPE": "q8_0", "OLLAMA_FLASH_ATTENTION": "1"}


def test_linux_kv_dal_servizio_systemd_dell_utente(monkeypatch, tmp_path):
    _, chiesti = _linux(monkeypatch, tmp_path, comandi={
        "systemctl show ollama --property=Environment": "Environment=\n",
        "systemctl --user show ollama --property=Environment":
            "Environment=OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q4_0\n"})
    kv = H.kv_rilevata()
    assert kv["tipo"] == "q4_0" and "systemd" in kv["fonte"]
    assert chiesti.index("systemctl show ollama --property=Environment") < \
        chiesti.index("systemctl --user show ollama --property=Environment")


def test_linux_servizio_di_sistema_senza_chiedere_quello_dell_utente(monkeypatch, tmp_path):
    _, chiesti = _linux(monkeypatch, tmp_path, comandi={
        "systemctl show ollama --property=Environment": "Environment=OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q8_0\n"})
    monkeypatch.setenv("OLLAMA_KV_CACHE_TYPE", "q4_0")          # il terminale di Verice non conta
    assert H.kv_rilevata()["tipo"] == "q8_0"
    assert not any("--user" in c for c in chiesti)


def test_windows_non_interroga_launchctl_ne_systemd(monkeypatch):
    chiesti = _simula(monkeypatch, "Windows", "AMD64")
    assert H.kv_rilevata()["tipo"] == "f16"
    assert chiesti == []


def test_env_esplicito_non_legge_fonti_esterne(monkeypatch):
    chiesti = _mac(monkeypatch, 24, extra={"launchctl getenv OLLAMA_KV_CACHE_TYPE": "q8_0"})
    assert H.kv_rilevata({}, sistema="Darwin")["tipo"] == "f16"
    assert not any(c.startswith("launchctl") for c in chiesti)


# ---------- comandi per la cache KV q8_0 ----------

def _codici(sistema):
    return "\n".join(p["codice"] for p in H.comandi_kv(sistema)["passi"])


def test_comandi_kv_windows():
    c = _codici("Windows")
    assert "setx OLLAMA_FLASH_ATTENTION 1" in c and "setx OLLAMA_KV_CACHE_TYPE q8_0" in c
    assert "launchctl" not in c and "systemctl" not in c


def test_comandi_kv_macos():
    c = _codici("Darwin")
    assert "launchctl setenv OLLAMA_FLASH_ATTENTION 1" in c and "launchctl setenv OLLAMA_KV_CACHE_TYPE q8_0" in c
    testi = " ".join(p["testo"] for p in H.comandi_kv("Darwin")["passi"])
    assert "barra dei menu" in testi and "riavvio" in testi


def test_comandi_kv_linux():
    c = _codici("Linux")
    assert "sudo systemctl edit ollama" in c
    assert '[Service]\nEnvironment="OLLAMA_FLASH_ATTENTION=1"\nEnvironment="OLLAMA_KV_CACHE_TYPE=q8_0"' in c
    assert "sudo systemctl restart ollama" in c
    assert "setx" not in c and "launchctl" not in c


def test_comandi_kv_sistema_sconosciuto_come_linux():
    assert H.comandi_kv(None)["sistema"] == "Linux" and "systemctl" in _codici(None)


def test_suggerimento_kv_linux_porta_i_comandi_systemd():
    hw = {"sistema": "Linux", "ram_gib": 32.0, "memoria_unificata": False,
          "gpu": [{"nome": "NVIDIA GeForce RTX 4060", "vram_gib": 8.0, "vram_libera_gib": 7.5, "fonte": "nvidia-smi"}]}
    s = H.consiglia(hw, MODELLI)["suggerimento_kv"]
    assert s and s["comandi"]["sistema"] == "Linux"
    assert s["variabili"] == {"OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_KV_CACHE_TYPE": "q8_0"}


@pytest.mark.parametrize("sistema", ["Darwin", "Linux", "Windows"])
def test_modalita_standard_senza_gergo(sistema):
    """La scheda della Modalità standard (motivo del modello) non parla di KV, VRAM o comandi."""
    hw = {"sistema": sistema, "ram_gib": 24.0, "memoria_unificata": sistema == "Darwin",
          "gpu": [] if sistema == "Darwin" else [{"nome": "NVIDIA GeForce RTX", "vram_gib": 8.0,
                                                  "vram_libera_gib": 8.0, "fonte": "nvidia-smi"}]}
    motivo = H.modello_da_scaricare(hw, [])["motivo"]
    for parola in ("KV", "VRAM", "q8_0", "launchctl", "systemctl", "setx", "Metal", "OLLAMA_"):
        assert parola not in motivo


def test_pannello_kv_solo_in_modalita_avanzata():
    # Dal Blocco 1 (Spazio di lavoro 2.0) CSS e JavaScript stanno in verice.css e verice.js.
    html = "".join((RADICE / "src/verice/static" / n).read_text(encoding="utf-8")
                   for n in ("index.html", "verice.css", "verice.js"))
    assert '<div id="computer" class="avanzato">' in html
    assert "body:not(.avanzata) .avanzato { display: none !important; }" in html
    assert "s.comandi" in html and 'pre class="comando"' in html


# ---------- lanciatori e fine riga ----------

def _file_git(*modelli):
    try:
        out = subprocess.run(["git", "ls-files", "-s", "--", *modelli], cwd=RADICE, capture_output=True,
                             text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode:
        return None
    return {riga.split("\t", 1)[1]: riga.split()[0] for riga in out.stdout.splitlines()}


def _script_unix():
    tracciati = _file_git("*.sh", "*.command")
    if tracciati is not None:
        return [RADICE / f for f in tracciati]
    return [p for p in list(RADICE.rglob("*.sh")) + list(RADICE.rglob("*.command"))
            if ".venv" not in p.parts and ".git" not in p.parts]


def test_script_unix_solo_lf_e_shebang():
    script = _script_unix()
    assert RADICE / "avvia_verice.sh" in script and RADICE / "avvia_verice.command" in script
    for p in script:
        dati = p.read_bytes()
        assert b"\r" not in dati, f"{p.relative_to(RADICE)} ha fine riga CRLF"
        assert dati.startswith(b"#!"), f"{p.relative_to(RADICE)} senza shebang"


def test_lanciatori_eseguibili_nel_repo():
    modi = _file_git("avvia_verice.sh", "avvia_verice.command")
    if modi:
        assert modi == {"avvia_verice.sh": "100755", "avvia_verice.command": "100755"}
        return
    # Fuori da git (la copia esportata della repo pubblica): i permessi sul disco.
    if os.name == "nt":
        pytest.skip("niente git e niente permessi POSIX su Windows")
    for nome in ("avvia_verice.sh", "avvia_verice.command"):
        assert os.access(RADICE / nome, os.X_OK), nome


def test_gitattributes_fissa_i_fine_riga():
    regole = {r.split()[0]: r.split()[1:] for r in (RADICE / ".gitattributes").read_text(encoding="utf-8").splitlines()
              if r.strip() and not r.startswith("#")}
    for est in ("*.sh", "*.command"):
        assert "eol=lf" in regole[est] and "text" in regole[est]
    for est in ("*.bat", "*.cmd", "*.ps1"):
        assert "eol=crlf" in regole[est] and "text" in regole[est]


def test_lanciatore_unix_contenuto():
    testo = (RADICE / "avvia_verice.sh").read_text(encoding="utf-8")
    assert testo.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in testo and 'BASH_SOURCE[0]' in testo
    assert "sudo apt install python3-venv" in testo
    assert "requirements-verice.txt" in testo and "exec ../.venv/bin/python -m verice" in testo
    cmd = (RADICE / "avvia_verice.command").read_text(encoding="utf-8")
    assert cmd.startswith("#!/usr/bin/env bash\n") and "avvia_verice.sh" in cmd


def _righe_bat():
    return (RADICE / "avvia_verice.bat").read_bytes().decode("ascii").split("\r\n")


def test_lanciatore_windows_reinstalla_se_cambiano_i_requisiti():
    """Come avvia_verice.sh: impronta di requirements-verice.txt in .venv, reinstallazione se cambia (così chi
    aveva già .venv riceve pypdf[crypto]), avvio con le dipendenze già presenti se pip fallisce senza rete."""
    dati = (RADICE / "avvia_verice.bat").read_bytes()
    assert b"\r\n" in dati and b"\n" not in dati.replace(b"\r\n", b"")              # solo CRLF
    testo = dati.decode("ascii")
    for pezzo in ('set "TIMBRO=.venv\\.requisiti-verice"', '"%VENV%" -c "%UGUALE%" >nul 2>nul',
                  "if not errorlevel 1 goto avvia\r\n:installa", '"%VENV%" -c "%IMPRONTA%" > "%TIMBRO%"',
                  "if errorlevel 1 goto pip_fallito", ":pip_fallito", "avvio con quelle gia' installate",
                  '"%VENV%" -m pip install --quiet --upgrade pip >nul 2>nul',
                  # requirements-verice.txt nella repo di sviluppo, requirements.txt in quella pubblica
                  'set "REQUISITI=requirements-verice.txt"',
                  'if not exist "%REQUISITI%" set "REQUISITI=requirements.txt"',
                  '"%VENV%" -m pip install --quiet -r "%REQUISITI%"'):
        assert pezzo in testo, pezzo
    # L'ordine: prima il controllo delle librerie (manca qualcosa: si installa), poi l'impronta.
    righe = _righe_bat()
    assert righe.index('"%VENV%" -c "import fastapi, uvicorn, httpx" >nul 2>nul') < righe.index('"%VENV%" -c "%UGUALE%" >nul 2>nul')
    # Nessun carattere che cmd interpreterebbe dentro le due righe di Python (niente doppi apici, %, &, |, <, >).
    for nome in ("IMPRONTA", "UGUALE"):
        riga = next(r for r in righe if r.startswith(f'set "{nome}='))
        codice = riga[len(f'set "{nome}='):-1]
        assert not any(c in codice for c in '"%&|<>^!'), nome


@pytest.mark.parametrize("nome", ["requirements-verice.txt", "requirements.txt"])
def test_lanciatore_windows_impronta_calcolata_dal_python_della_venv(tmp_path, nome):
    """Le due righe di Python del .bat, eseguite davvero: senza timbro o con requisiti cambiati si reinstalla.
    Con l'uno o l'altro file dei requisiti (sviluppo o repo pubblica)."""
    righe = _righe_bat()
    codice = {n: next(r for r in righe if r.startswith(f'set "{n}='))[len(f'set "{n}='):-1] for n in ("IMPRONTA", "UGUALE")}
    (tmp_path / ".venv").mkdir()
    req = tmp_path / nome
    req.write_text("fastapi\nuvicorn\nhttpx\n")
    esegui = lambda n: subprocess.run([sys.executable, "-c", codice[n]], cwd=tmp_path, capture_output=True, text=True)
    assert esegui("UGUALE").returncode == 1                                    # primo avvio: niente timbro
    (tmp_path / ".venv" / ".requisiti-verice").write_text(esegui("IMPRONTA").stdout)   # dopo pip riuscito
    assert esegui("UGUALE").returncode == 0                                    # secondo avvio: niente pip
    req.write_text("fastapi\nuvicorn\nhttpx\npypdf[crypto]>=5.0.0\n")
    assert esegui("UGUALE").returncode == 1                                    # requisiti cambiati: si reinstalla


# Prova vera del lanciatore con bash e un python finto: crea .venv, installa, avvia; poi non
# reinstalla; manca venv (Debian); .venv di Windows non toccato.
PY_FINTO = """#!/bin/sh
[ -n "$VERICE_SENZA_PYTHON" ] && exit 1
case "$*" in
  "-m venv .venv") mkdir -p .venv/bin && cp "$VERICE_STUB/venvpython" .venv/bin/python && chmod +x .venv/bin/python ;;
  *ensurepip*) [ -n "$VERICE_SENZA_VENV" ] && exit 1; exit 0 ;;
  *"version_info[0]"*) echo 3.12 ;;
  *) exit 0 ;;
esac
"""
VENV_PY_FINTO = """#!/bin/sh
case "$*" in
  "-m verice"*) echo "AVVIATO $*" ;;
  "-m pip install --quiet --upgrade pip") [ -n "$VERICE_OFFLINE$VERICE_UPGRADE_KO" ] && exit 1; echo "PIP $*" ;;
  "-m pip install"*) [ -n "$VERICE_OFFLINE" ] && { echo "pip: rete non raggiungibile" >&2; exit 1; }; echo "PIP $*" ;;
  *"import fastapi"*) [ -n "$VERICE_SENZA_DIPENDENZE" ] && exit 1 ;;
  *"version_info < (3, 10)"*) [ -n "$VERICE_VENV_VECCHIO" ] && exit 1 ;;
esac
exit 0
"""


def _bash():
    if sys.platform == "win32":
        for p in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe"):
            if os.path.isfile(p):
                return p
        return None          # niente bash di WSL: vedrebbe un altro filesystem
    return shutil.which("bash")


@pytest.fixture
def lanciatore(tmp_path):
    bash = _bash()
    if not bash:
        pytest.skip("bash non disponibile")
    cartella = tmp_path / "verice"
    (cartella / "src").mkdir(parents=True)
    shutil.copy(RADICE / "avvia_verice.sh", cartella / "avvia_verice.sh")
    (cartella / "requirements-verice.txt").write_bytes(b"fastapi\nuvicorn\nhttpx\n")
    stub = tmp_path / "stub"
    stub.mkdir()
    for nome in ("python3.14", "python3.13", "python3.12", "python3.11", "python3.10", "python3"):
        (stub / nome).write_bytes(PY_FINTO.encode())
        (stub / nome).chmod(0o755)
    (stub / "venvpython").write_bytes(VENV_PY_FINTO.encode())

    def lancia(**env_extra):
        env = {**os.environ, "VERICE_STUB": stub.as_posix(), **env_extra}
        env["PATH"] = str(stub) + os.pathsep + env.get("PATH", "")
        p = subprocess.run([bash, "avvia_verice.sh", "--non-aprire"], cwd=cartella, env=env,
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        return p.returncode, p.stdout + p.stderr

    lancia.cartella = cartella
    return lancia


def test_lanciatore_primo_avvio_e_secondo(lanciatore):
    codice, out = lanciatore()
    assert codice == 0, out
    assert "Primo avvio" in out and "PIP -m pip install --quiet -r requirements-verice.txt" in out
    assert "AVVIATO -m verice --non-aprire" in out
    assert (lanciatore.cartella / ".venv" / ".requisiti-verice").is_file()
    codice, out = lanciatore()
    assert codice == 0 and "Installo" not in out and "AVVIATO" in out
    # requisiti cambiati: si reinstalla
    (lanciatore.cartella / "requirements-verice.txt").write_bytes(b"fastapi\nuvicorn\nhttpx\nnuovo\n")
    codice, out = lanciatore()
    assert codice == 0 and "Installo" in out


def test_lanciatore_nella_repo_pubblica_usa_requirements_txt(lanciatore):
    (lanciatore.cartella / "requirements-verice.txt").unlink()
    (lanciatore.cartella / "requirements.txt").write_bytes(b"fastapi\nuvicorn\nhttpx\n")
    codice, out = lanciatore()
    assert codice == 0, out
    assert "PIP -m pip install --quiet -r requirements.txt" in out and "AVVIATO" in out
    assert "Installo" not in lanciatore()[1]
    (lanciatore.cartella / "requirements.txt").write_bytes(b"fastapi\nuvicorn\nhttpx\nnuovo\n")
    assert "Installo" in lanciatore()[1]


def test_lanciatore_preferisce_i_requisiti_di_verice_se_ci_sono_tutti_e_due(lanciatore):
    (lanciatore.cartella / "requirements.txt").write_bytes(b"altro\n")
    codice, out = lanciatore()
    assert codice == 0 and "PIP -m pip install --quiet -r requirements-verice.txt" in out


def test_lanciatore_senza_modulo_venv_spiega_apt(lanciatore):
    codice, out = lanciatore(VERICE_SENZA_VENV="1")
    assert codice == 1 and "sudo apt install python3-venv" in out and "python3.12-venv" in out
    assert not (lanciatore.cartella / ".venv").exists()


def test_lanciatore_senza_python_spiega_cosa_installare(lanciatore):
    codice, out = lanciatore(VERICE_SENZA_PYTHON="1")
    assert codice == 1 and "Serve Python 3.10" in out


def test_lanciatore_non_tocca_un_venv_di_windows(lanciatore):
    (lanciatore.cartella / ".venv" / "Scripts").mkdir(parents=True)
    codice, out = lanciatore()
    assert codice == 1 and "avvia_verice.bat" in out
    assert (lanciatore.cartella / ".venv" / "Scripts").is_dir()


def test_lanciatore_parte_offline_con_venv_gia_popolata(lanciatore):
    assert lanciatore()[0] == 0
    timbro = (lanciatore.cartella / ".venv" / ".requisiti-verice").read_text()
    (lanciatore.cartella / "requirements-verice.txt").write_bytes(b"fastapi\nuvicorn\nhttpx\nnuovo\n")
    codice, out = lanciatore(VERICE_OFFLINE="1")
    assert codice == 0 and "senza rete" in out and "AVVIATO" in out
    # il timbro resta quello vecchio: al prossimo avvio con la rete si riprova
    assert (lanciatore.cartella / ".venv" / ".requisiti-verice").read_text() == timbro


def test_lanciatore_offline_senza_dipendenze_si_ferma_e_lo_dice(lanciatore):
    codice, out = lanciatore(VERICE_OFFLINE="1", VERICE_SENZA_DIPENDENZE="1")
    assert codice == 1 and "controlla la connessione" in out and "AVVIATO" not in out


def test_lanciatore_aggiornare_pip_non_blocca(lanciatore):
    codice, out = lanciatore(VERICE_UPGRADE_KO="1")
    assert codice == 0 and "PIP -m pip install --quiet -r requirements-verice.txt" in out and "AVVIATO" in out


def test_lanciatore_rifà_un_venv_con_python_vecchio(lanciatore):
    assert lanciatore()[0] == 0
    codice, out = lanciatore(VERICE_VENV_VECCHIO="1")
    assert codice == 0 and "troppo vecchio" in out and "Primo avvio" in out and "AVVIATO" in out


def test_lanciatore_cerca_prima_python_3_14(lanciatore, tmp_path):
    stub = tmp_path / "stub"
    for nome in ("python3.13", "python3.12", "python3.11", "python3.10", "python3"):
        (stub / nome).write_bytes(b"#!/bin/sh\nexit 1\n")          # nessuno di questi va bene
    codice, out = lanciatore()
    assert codice == 0 and "Primo avvio" in out and "AVVIATO" in out


def test_lanciatore_rifà_un_venv_rotto(lanciatore):
    rotto = lanciatore.cartella / ".venv" / "bin"
    rotto.mkdir(parents=True)
    (rotto / "python").write_bytes(b"#!/bin/sh\nexit 1\n")
    (rotto / "python").chmod(0o755)
    codice, out = lanciatore()
    assert codice == 0 and "non funziona più" in out and "AVVIATO" in out


# ---------- browser ----------

class _Popen:
    def __init__(self):
        self.chiamate = []

    def __call__(self, argomenti, **kw):
        self.chiamate.append((argomenti, kw))


def test_browser_macos_usa_open(monkeypatch):
    p = _Popen()
    assert avvio.apri_browser("http://127.0.0.1:7870", sistema="Darwin", env={}, popen=p)
    assert p.chiamate[0][0] == ["open", "http://127.0.0.1:7870"]


def test_browser_linux_grafico_usa_xdg_open(monkeypatch):
    monkeypatch.setattr(avvio.shutil, "which", lambda n: "/usr/bin/xdg-open" if n == "xdg-open" else None)
    p = _Popen()
    assert avvio.apri_browser("http://127.0.0.1:7870", sistema="Linux", env={"WAYLAND_DISPLAY": "wayland-0"}, popen=p)
    argomenti, kw = p.chiamate[0]
    assert argomenti == ["xdg-open", "http://127.0.0.1:7870"] and kw["start_new_session"] is True


def test_browser_linux_senza_schermo_stampa_indirizzo_e_tunnel(monkeypatch, capsys):
    monkeypatch.setattr(avvio.webbrowser, "open", lambda u: pytest.fail("niente browser senza schermo"))
    p = _Popen()
    assert not avvio.apri_browser("http://127.0.0.1:7871", sistema="Linux",
                                  env={"SSH_CONNECTION": "10.0.0.2 50000 10.0.0.1 22"}, popen=p)
    out = capsys.readouterr().out
    assert "http://127.0.0.1:7871" in out and "ssh -L 7871:127.0.0.1:7871" in out
    assert p.chiamate == []


def test_browser_che_fallisce_stampa_indirizzo(monkeypatch, capsys):
    def rotto(*a, **kw):
        raise FileNotFoundError("open")

    assert not avvio.apri_browser("http://127.0.0.1:7870", sistema="Darwin", env={}, popen=rotto)
    assert "http://127.0.0.1:7870" in capsys.readouterr().out


# ---------- Vulnerability Scanner: percorsi ----------

def test_scanner_espande_la_tilde(monkeypatch, tmp_path):
    casa = tmp_path / "casa"
    (casa / "progetto").mkdir(parents=True)
    (casa / "progetto" / "app.py").write_text("print('ciao')\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(casa))
    monkeypatch.setenv("USERPROFILE", str(casa))
    s = MS.Scansione()
    elementi = MS.elementi_da_percorso("~/progetto", s)
    assert [e.percorso for e in elementi] == ["app.py"]
    assert Path(s.radice) == (casa / "progetto").resolve()


def _symlink_o_salta(sorgente, destinazione, cartella=False):
    try:
        os.symlink(sorgente, destinazione, target_is_directory=cartella)
    except (OSError, NotImplementedError):
        pytest.skip("collegamenti simbolici non permessi su questo sistema")


def test_scanner_radice_dietro_un_collegamento_non_blocca(tmp_path):
    """Come /tmp → /private/tmp su macOS: la radice scelta è un collegamento a una cartella vera."""
    vera = tmp_path / "private" / "tmp" / "progetto"
    (vera / "src").mkdir(parents=True)
    (vera / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (vera / "README.md").write_text("# prova\n", encoding="utf-8")
    alias = tmp_path / "tmp"
    _symlink_o_salta(tmp_path / "private" / "tmp", alias, cartella=True)
    s = MS.Scansione()
    elementi = MS.elementi_da_percorso(str(alias / "progetto"), s)
    assert sorted(e.percorso for e in elementi) == ["README.md", "src/app.py"]
    assert not s.saltati
    # anche un singolo file dietro il collegamento
    s = MS.Scansione()
    assert [e.percorso for e in MS.elementi_da_percorso(str(alias / "progetto" / "README.md"), s)] == ["README.md"]


def test_scanner_collegamento_che_esce_resta_bloccato(tmp_path):
    vera = tmp_path / "private" / "progetto"
    vera.mkdir(parents=True)
    (vera / "app.py").write_text("x = 1\n", encoding="utf-8")
    fuori = tmp_path / "segreti"
    fuori.mkdir()
    (fuori / "chiave.py").write_text("SEGRETO = 'no'\n", encoding="utf-8")
    alias = tmp_path / "alias"
    _symlink_o_salta(vera, alias, cartella=True)
    _symlink_o_salta(fuori / "chiave.py", vera / "link.py")
    s = MS.Scansione()
    elementi = MS.elementi_da_percorso(str(alias), s)
    assert [e.percorso for e in elementi] == ["app.py"]
    assert s.saltati == [{"nome": "link.py", "motivo": "collegamento che porta fuori dalla cartella scelta"}]


# ---------- Programmatore: Docker ----------

def _sandbox():
    from verice.vestiti.codice import sandbox
    return sandbox


@pytest.mark.parametrize("arch, piattaforma", [("aarch64", "linux/arm64"), ("arm64", "linux/arm64"),
                                                ("x86_64", "linux/amd64"), ("AMD64", "linux/amd64"),
                                                ("", None), ("riscv64", None)])
def test_piattaforma_dal_demone(arch, piattaforma):
    assert C.piattaforma_da_architettura(arch) == piattaforma


def test_docker_su_apple_silicon_senza_amd64_forzato():
    sb = _sandbox()
    assert sb.piattaforma_nativa("arm64") == "linux/arm64"
    assert sb.piattaforma_nativa("aarch64") == "linux/arm64"
    cmd = sb.comando("prova", piattaforma=C.piattaforma_da_architettura("aarch64"))
    assert cmd[cmd.index("--platform") + 1] == "linux/arm64"
    assert "linux/amd64" not in cmd


def test_docker_senza_volumi_montati():
    """I file entrano da stdin in un tmpfs: nessun percorso dell'host (né /private/tmp) nel container."""
    cmd = _sandbox().comando("prova")
    assert not {"-v", "--volume", "--mount"} & set(cmd)
    assert not any(a.startswith(("-v=", "--volume=", "--mount=")) for a in cmd)


def test_esegui_docker_usa_la_piattaforma_del_demone(monkeypatch):
    """La piattaforma dichiarata dal demone (caso Rosetta) arriva come parametro: lo stato del
    modulo della sandbox non si tocca."""
    sb = _sandbox()
    viste = []
    monkeypatch.setattr(sb, "PIATTAFORMA", "linux/amd64")
    monkeypatch.setattr(sb, "esegui_test", lambda *a, **kw: viste.append(kw.get("piattaforma")) or {"esito": "ok"})
    monkeypatch.setattr(C, "_PIATTAFORMA_DEMONE", "linux/arm64")
    C._esegui_docker({"a.py": "x"}, ["test_a"])
    monkeypatch.setattr(C, "_PIATTAFORMA_DEMONE", None)
    C._esegui_docker({"a.py": "x"}, ["test_a"])
    assert viste == ["linux/arm64", None] and sb.PIATTAFORMA == "linux/amd64"


def test_sandbox_del_programmatore_dentro_il_pacchetto():
    """La sandbox vive nel vestito: il Programmatore non importa nulla fuori da src/verice."""
    sb = _sandbox()
    assert sb.__name__ == "verice.vestiti.codice.sandbox"
    cmd = sb.comando("prova")
    for opzione in ("--network", "--read-only", "--cap-drop", "--pull", "--user", "--pids-limit"):
        assert opzione in cmd
    assert cmd[cmd.index("--network") + 1] == "none" and cmd[cmd.index("--pull") + 1] == "never"
    assert sb.MARCATORE in sb.AVVIO and sb.MARCATORE_EVENTO in sb.AVVIO


def test_stato_sandbox_legge_l_architettura_del_demone(monkeypatch):
    monkeypatch.setattr(H, "trova_docker", lambda: "/opt/homebrew/bin/docker")
    monkeypatch.setattr(C, "_PIATTAFORMA_DEMONE", None)
    lanciati = []

    def run(argomenti, **kw):
        lanciati.append(argomenti[0])
        out = "28.1.1 aarch64\n" if argomenti[1] == "info" else "[]"
        return subprocess.CompletedProcess(argomenti, 0, stdout=out, stderr="")

    monkeypatch.setattr(C.subprocess, "run", run)
    assert C.stato_sandbox() == (True, "")
    assert C._PIATTAFORMA_DEMONE == "linux/arm64"
    assert lanciati == ["/opt/homebrew/bin/docker"] * 2        # percorso assoluto, non «docker» dal PATH


def test_trova_docker_su_macos_nei_percorsi_standard():
    presenti = {"/opt/homebrew/bin/docker"}
    assert H.trova_docker("Darwin", which=lambda n: None, eseguibile=presenti.__contains__) == "/opt/homebrew/bin/docker"
    for q in ("~/.orbstack/bin/docker", "~/.rd/bin/docker", "/Applications/Docker.app/Contents/Resources/bin/docker"):
        q = os.path.expanduser(q)
        assert H.trova_docker("Darwin", which=lambda n: None, eseguibile={q}.__contains__) == q
    assert H.trova_docker("Darwin", which=lambda n: None, eseguibile=lambda p: False) is None


@pytest.mark.parametrize("percorso", ["/snap/bin/docker", "~/.rd/bin/docker", "/usr/local/bin/docker"])
def test_trova_docker_su_linux_nei_percorsi_standard(percorso):
    percorso = os.path.expanduser(percorso)
    assert H.trova_docker("Linux", which=lambda n: None, eseguibile={percorso}.__contains__) == percorso


def test_trova_docker_prima_il_path_e_niente_ripieghi_su_windows():
    assert H.trova_docker("Darwin", which=lambda n: "/usr/bin/docker", eseguibile=lambda p: True) == "/usr/bin/docker"
    assert H.trova_docker("Windows", which=lambda n: None, eseguibile=lambda p: True) is None


def test_assicura_docker_nel_path_aggiunge_la_cartella(monkeypatch):
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin"]))
    trovato = H.assicura_docker_nel_path("Darwin", which=lambda n: None,
                                         eseguibile={"/usr/local/bin/docker"}.__contains__)
    assert trovato == "/usr/local/bin/docker"
    assert os.environ["PATH"].split(os.pathsep)[0] == "/usr/local/bin"
    # una seconda volta non la ripete
    H.assicura_docker_nel_path("Darwin", which=lambda n: None, eseguibile={"/usr/local/bin/docker"}.__contains__)
    assert os.environ["PATH"].split(os.pathsep).count("/usr/local/bin") == 1


def test_assicura_docker_nel_path_non_tocca_un_path_che_va_gia(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin")
    H.assicura_docker_nel_path("Darwin", which=lambda n: "/usr/bin/docker", eseguibile=lambda p: True)
    assert os.environ["PATH"] == "/usr/bin"


def test_il_vestito_programmatore_non_tocca_il_path(monkeypatch):
    """Il PATH lo tocca solo lo scheletro (crea_app), non un plugin al caricamento."""
    from verice.vestiti.codice import plugin
    chiamato = []
    monkeypatch.setattr(H, "assicura_docker_nel_path", lambda *a, **kw: chiamato.append(1))
    monkeypatch.setenv("PATH", "/usr/bin")
    plugin.inizializza({})
    assert chiamato == [] and os.environ["PATH"] == "/usr/bin"


def test_mac_24gb_q8_0_codice_sceglie_qwen9b_e_48gb_sceglie_devstral(monkeypatch):
    _mac(monkeypatch, 24)
    hw24 = H.rileva()
    c24 = H.consiglia(hw24, MODELLI, kv_type="q8_0")
    scelte24 = {x["compito"]: H.modello_per_compito(c24, x["compito"])["nome"] for x in c24["compiti"]}
    assert scelte24["codice"] == "qwen3.5:9b"
    assert scelte24["chat"] == "gemma4:12b"
    assert scelte24["rapporto"] == "gemma4:26b-a4b-it-qat"

    _mac(monkeypatch, 48, chip="Apple M4 Max")
    hw48 = H.rileva()
    c48 = H.consiglia(hw48, MODELLI, kv_type="q8_0")
    scelte48 = {x["compito"]: H.modello_per_compito(c48, x["compito"])["nome"] for x in c48["compiti"]}
    assert scelte48["codice"] == "devstral-small-2:24b"
    assert scelte48["rapporto"] == "gemma4:26b-a4b-it-qat"
