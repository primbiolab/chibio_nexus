# detener_servicio.ps1 -Servicio <nombre>
# Detiene UN servicio NSSM puntual (ChibioCamera o ChibioTunnel). Para volver a
# encenderlo el panel usa reiniciar_servicio.ps1 (arranca si esta detenido).
# Requiere ejecutarse elevado (el lanzador lo invoca via Start-Process -Verb RunAs).

param(
    [Parameter(Mandatory = $true)]
    [string]$Servicio
)

$ErrorActionPreference = "Continue"

Write-Host "Deteniendo $Servicio..." -ForegroundColor Cyan

try {
    Stop-Service -Name $Servicio -ErrorAction Stop
    Write-Host "  $Servicio -> Stopped" -ForegroundColor Green
} catch {
    Write-Host "  ERROR deteniendo $Servicio : $($_.Exception.Message)" -ForegroundColor Red
}

Start-Sleep -Seconds 2
Write-Host "Listo." -ForegroundColor Green
Start-Sleep -Seconds 2
