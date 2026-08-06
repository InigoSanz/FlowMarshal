@echo off
rem ---------------------------------------------------------------------------
rem Lanzador de FlowMarshal para CMD.
rem
rem Ejecuta la CLI desde el checkout del repositorio sin activar el entorno
rem virtual y SIN cambiar el directorio actual: 'flowmarshal init' y 'doctor' deben
rem operar sobre el proyecto del usuario, no sobre el de FlowMarshal. Por eso se usa
rem 'uv run --project' en lugar de un pushd a la raiz.
rem
rem Uso: scripts\flowmarshal.cmd doctor
rem ---------------------------------------------------------------------------
setlocal EnableExtensions

set "FLOWMARSHAL_ROOT=%~dp0.."

where uv >nul 2>&1
if errorlevel 1 (
    echo [flowmarshal] No se ha encontrado 'uv' en el PATH.
    echo [flowmarshal] Instalalo con: winget install --id astral-sh.uv -e
    exit /b 127
)

uv run --project "%FLOWMARSHAL_ROOT%" flowmarshal %*
exit /b %ERRORLEVEL%
