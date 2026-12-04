param(
    [ValidatePattern('^[A-Za-z0-9_.-]{1,32}$')]
    [string]$Distro = 'Ubuntu',
    [ValidateRange(1,65535)]
    [int]$Port = 8000,
    [string]$Checkout = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
)
$ErrorActionPreference = 'Stop'
$prepare = Join-Path $PSScriptRoot 'network.ps1'
if (-not (Test-Path -LiteralPath $prepare)) {
    throw 'network.ps1 is missing. Extract the complete PGA deployment package and retry.'
}

# Compatibility entry point: keep the historical parameters/defaults but route all
# installation through the shared Prepare flow and preserve its success/failure code.
& $prepare -Mode Prepare -Distro $Distro -Port $Port -Checkout $Checkout
if (-not $?) { exit 1 }
if ($LASTEXITCODE -is [int] -and $LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
exit 0
