#Requires -Version 5.1
<#
.SYNOPSIS
    Lanzador de FlowMarshal para PowerShell.

.DESCRIPTION
    Ejecuta la CLI desde el checkout del repositorio sin activar el entorno
    virtual y SIN cambiar el directorio actual: 'flowmarshal init' y 'doctor' deben
    operar sobre el proyecto del usuario, no sobre el de FlowMarshal. Por eso se usa
    'uv run --project' en lugar de un Push-Location a la raiz.

    Propaga el codigo de salida de la CLI.

.EXAMPLE
    .\scripts\flowmarshal.ps1 doctor

.EXAMPLE
    .\scripts\flowmarshal.ps1 agent probe claude
#>
[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Arguments
)

$ErrorActionPreference = 'Stop'

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Error "No se ha encontrado 'uv' en el PATH. Instalalo con: winget install --id astral-sh.uv -e"
    exit 127
}

$repositoryRoot = Split-Path -Parent $PSScriptRoot

if ($null -eq $Arguments) { $Arguments = @() }

& uv run --project $repositoryRoot flowmarshal @Arguments
exit $LASTEXITCODE
