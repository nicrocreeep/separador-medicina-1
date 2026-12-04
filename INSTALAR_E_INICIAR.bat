@echo off
setlocal
cd /d "%~dp0"
title Instalador - Organizador Medicina Desktop

where py >nul 2>nul
if errorlevel 1 (
  echo Python nao foi encontrado.
  echo Instale Python 3.12 de 64 bits e marque "Add Python to PATH".
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Criando ambiente virtual...
  py -3.12 -m venv .venv
  if errorlevel 1 (
    echo Nao foi possivel criar o ambiente. Confirme se Python 3.12 esta instalado.
    pause
    exit /b 1
  )
)

call ".venv\Scripts\activate.bat"
python -m pip install --upgrade pip
if errorlevel 1 goto :error
python -m pip install -r requirements-desktop.txt
if errorlevel 1 goto :error

echo.
echo Instalacao concluida. Iniciando Organizador Medicina...
python desktop_app.py
if errorlevel 1 goto :error
goto :end

:error
echo.
echo Ocorreu um erro na instalacao ou inicializacao.
pause
:end
endlocal
