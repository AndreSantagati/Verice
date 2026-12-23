@echo off
rem Verice - avvio su Windows (doppio clic). Crea .venv al primo avvio se manca;
rem lo aggiorna se cambiano i requisiti.
setlocal
cd /d "%~dp0"
set "VENV=.venv\Scripts\python.exe"
if exist "%VENV%" (
  "%VENV%" -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
  if errorlevel 1 (
    echo L'ambiente .venv usa un Python troppo vecchio: lo ricreo.
    rmdir /s /q .venv
  )
)
if exist "%VENV%" goto dipendenze
set "PY="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY goto senza_python
echo Primo avvio: creo l'ambiente Python in .venv...
%PY% -m venv .venv
if errorlevel 1 goto errore_venv
:dipendenze
rem Come avvia_verice.sh: reinstallo quando il file dei requisiti cambia (impronta SHA-256 in .venv)
rem o se manca qualcosa. Il calcolo lo fa il Python di .venv: niente certutil, niente for /f.
rem I requisiti: requirements-verice.txt nella repo di sviluppo, requirements.txt in quella pubblica.
set "REQUISITI=requirements-verice.txt"
if not exist "%REQUISITI%" set "REQUISITI=requirements.txt"
set "TIMBRO=.venv\.requisiti-verice"
set "IMPRONTA=import hashlib, pathlib; r = pathlib.Path('requirements-verice.txt'); r = r if r.is_file() else pathlib.Path('requirements.txt'); print(hashlib.sha256(r.read_bytes()).hexdigest())"
set "UGUALE=import hashlib, pathlib, sys; r = pathlib.Path('requirements-verice.txt'); r = r if r.is_file() else pathlib.Path('requirements.txt'); t = pathlib.Path('.venv/.requisiti-verice'); h = hashlib.sha256(r.read_bytes()).hexdigest(); sys.exit(0 if t.is_file() and t.read_text().strip() == h else 1)"
"%VENV%" -c "import fastapi, uvicorn, httpx" >nul 2>nul
if errorlevel 1 goto installa
"%VENV%" -c "%UGUALE%" >nul 2>nul
if not errorlevel 1 goto avvia
:installa
echo Installo le dipendenze di Verice...
rem Aggiornare pip e' un di piu': senza rete non deve fermare l'avvio.
"%VENV%" -m pip install --quiet --upgrade pip >nul 2>nul
"%VENV%" -m pip install --quiet -r "%REQUISITI%"
if errorlevel 1 goto pip_fallito
"%VENV%" -c "%IMPRONTA%" > "%TIMBRO%"
goto avvia
:pip_fallito
rem Offline con .venv gia' popolata: si parte con quello che c'e' e si riprova al prossimo avvio.
"%VENV%" -c "import fastapi, uvicorn, httpx" >nul 2>nul
if errorlevel 1 goto errore_pip
echo Non riesco a scaricare le dipendenze (sei senza rete?): avvio con quelle gia' installate.
:avvia
rem Strumenti di sicurezza (bandit, semgrep, trivy, nmap): chiede una volta sola, non ferma mai l'avvio.
if exist "scripts\installa_strumenti.py" "%VENV%" "scripts\installa_strumenti.py" --avvio
cd src
"..\%VENV%" -m verice %*
if errorlevel 1 pause
exit /b
:senza_python
echo Serve Python 3.10 o piu' recente: https://www.python.org/downloads/
pause
exit /b 1
:errore_venv
echo Non riesco a creare .venv. Cancella la cartella .venv e riprova.
if exist .venv rmdir /s /q .venv
pause
exit /b 1
:errore_pip
echo Installazione delle dipendenze fallita: controlla la connessione e riprova.
pause
exit /b 1
