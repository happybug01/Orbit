# Construit l'application autonome pour Windows.
#
#   .\packaging\build.ps1
#   $env:ORBIT_UPDATE_URL = "https://…/latest.json" ; .\packaging\build.ps1
#
# Résultat : dist\Orbit\Orbit.exe (dossier complet à distribuer, pas l'exe seul).

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

python -m pip install --quiet --upgrade pyinstaller

$buildinfo = "orbit\_buildinfo.py"
if (Test-Path $buildinfo) { Remove-Item $buildinfo }

if ($env:ORBIT_UPDATE_URL) {
    $escaped = $env:ORBIT_UPDATE_URL.Replace('\', '\\').Replace('"', '\"')
    Set-Content -Path $buildinfo -Value "UPDATE_URL = `"$escaped`"" -Encoding UTF8
    Write-Host "Source de MAJ gravée : $env:ORBIT_UPDATE_URL"
}

python -m PyInstaller packaging\orbit.spec --noconfirm --clean

if (Test-Path $buildinfo) { Remove-Item $buildinfo }

Write-Host ""
Write-Host "Terminé :"
Get-ChildItem dist | Format-Table Name, Length
