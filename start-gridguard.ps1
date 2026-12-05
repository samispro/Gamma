param(
    [switch]$Live,
    [switch]$NoSimulator,
    [switch]$NoBroker,
    [switch]$Prod
)

if ($Live) {
    $NoSimulator = $true
    $env:DEFAULT_ACTIVE_SOURCE = "esp32"
}

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $RootDir "backend"
$FrontendDir = Join-Path $RootDir "frontend"

function Resolve-BackendPython {
    $candidates = @(
        (Join-Path $BackendDir ".venv\Scripts\python.exe"),
        (Join-Path $RootDir ".wt\backend\.venv\Scripts\python.exe")
    )
    foreach ($p in $candidates) {
        if (Test-Path $p) { return $p }
    }
    $py = Get-Command python -ErrorAction SilentlyContinue
    if ($py) { return $py.Source }
    throw "Python 3.11+ not found. Create backend\.venv or add python to PATH."
}

function Test-PortOpen {
    param([int]$Port)
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        $connected = $iar.AsyncWaitHandle.WaitOne(200, $false)
        if ($connected) { $client.EndConnect($iar) }
        $client.Close()
        return $connected
    } catch {
        return $false
    }
}

$PythonExe = Resolve-BackendPython
$procs = @()

Write-Host "Starting GridGuard stack from $RootDir ..." -ForegroundColor Cyan

# Ensure backend/.env exists
$BackendEnv = Join-Path $BackendDir ".env"
$BackendEnvExample = Join-Path $BackendDir ".env.example"
if (-not (Test-Path $BackendEnv) -and (Test-Path $BackendEnvExample)) {
    Copy-Item $BackendEnvExample $BackendEnv
    Write-Host "Created backend\.env from .env.example" -ForegroundColor DarkGray
}

# Ensure frontend/.env.local exists
$FrontendEnv = Join-Path $FrontendDir ".env.local"
$FrontendEnvExample = Join-Path $FrontendDir ".env.example"
if (-not (Test-Path $FrontendEnv) -and (Test-Path $FrontendEnvExample)) {
    Copy-Item $FrontendEnvExample $FrontendEnv
    Write-Host "Created frontend\.env.local from .env.example" -ForegroundColor DarkGray
}

# Ensure frontend dependencies are installed
if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
    Write-Host "Installing frontend npm dependencies..." -ForegroundColor Yellow
    Push-Location $FrontendDir
    try { npm install } finally { Pop-Location }
}

try {
    # 1. MQTT Broker (Mosquitto)
    if (-not $NoBroker) {
        if (Test-PortOpen -Port 1883) {
            Write-Host "[MQTT] Broker already listening on 127.0.0.1:1883" -ForegroundColor Green
        } else {
            $mosq = Get-Command mosquitto -ErrorAction SilentlyContinue
            if ($mosq) {
                Write-Host "[MQTT] Starting Mosquitto on port 1883..." -ForegroundColor Green
                $procs += Start-Process -FilePath $mosq.Source -ArgumentList "-p", "1883" -PassThru -NoNewWindow
                Start-Sleep -Seconds 1
            } else {
                Write-Host "[MQTT] mosquitto not found on PATH; continuing (backend will connect to configured broker)" -ForegroundColor Yellow
            }
        }
    }

    # 2. FastAPI Backend
    Write-Host "[Backend] Starting FastAPI on http://localhost:8000 ..." -ForegroundColor Green
    $procs += Start-Process -FilePath $PythonExe `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000" `
        -WorkingDirectory $BackendDir `
        -PassThru -NoNewWindow

    # Wait briefly for backend health
    for ($i = 0; $i -lt 20; $i++) {
        if (Test-PortOpen -Port 8000) { break }
        Start-Sleep -Milliseconds 500
    }

    # 3. Sensor Simulator (optional)
    if (-not $NoSimulator) {
        Write-Host "[Simulator] Starting SensorSimulator (site=lab1, node=sim-01)..." -ForegroundColor Green
        $procs += Start-Process -FilePath $PythonExe `
            -ArgumentList "-m", "simulator.sensor_simulator" `
            -WorkingDirectory $BackendDir `
            -PassThru -NoNewWindow
    }

    # 4. Next.js Frontend
    $npmCmd = if ($Prod) { "start" } else { "dev" }
    Write-Host "[Frontend] Starting Next.js ($npmCmd) on http://localhost:3000 ..." -ForegroundColor Green
    $procs += Start-Process -FilePath "cmd.exe" `
        -ArgumentList "/c", "npm run $npmCmd" `
        -WorkingDirectory $FrontendDir `
        -PassThru -NoNewWindow

    Write-Host ""
    Write-Host "GridGuard is running:" -ForegroundColor Cyan
    Write-Host "  Operator Dashboard : http://localhost:3000" -ForegroundColor White
    Write-Host "  Judge Read-Only    : http://localhost:3000/judge" -ForegroundColor White
    Write-Host "  Backend API Docs   : http://localhost:8000/docs" -ForegroundColor White
    Write-Host "  Backend Health     : http://localhost:8000/api/health" -ForegroundColor White
    Write-Host ""
    Write-Host "Press Ctrl+C to stop all services." -ForegroundColor Yellow

    while ($true) {
        Start-Sleep -Seconds 1
    }
}
finally {
    Write-Host "`nStopping GridGuard services..." -ForegroundColor Yellow
    foreach ($p in $procs) {
        if ($p -and -not $p.HasExited) {
            try { taskkill /PID $p.Id /T /F 2>$null | Out-Null } catch {}
        }
    }
    Write-Host "All GridGuard services stopped." -ForegroundColor Cyan
}
