# Servico persistente do envio autorizado pela PWA.
# A URL do banco e lida na DGX por SSH com chave (BatchMode); nenhuma senha fica
# em linha de comando, arquivo de configuracao ou tarefa agendada.
$ErrorActionPreference = "Stop"

$project = "C:\projects\local-ai-job-agent"
$python = Join-Path $project ".venv\Scripts\python.exe"
$logDir = Join-Path $project "data\logs"
$log = Join-Path $logDir "submit-worker-serve.log"

if (-not (Test-Path $python)) { throw "Python virtualenv nao encontrado: $python" }
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$raw = ""
for ($tentativa = 0; $tentativa -lt 12; $tentativa++) {
    try {
        $raw = (ssh -o BatchMode=yes -o ConnectTimeout=20 addam@dgx-spark 'bash /tmp/get_db_url.sh' 2>$null).Trim()
        if ($LASTEXITCODE -eq 0 -and $raw) { break }
    } catch {
        $raw = ""
    }
    Start-Sleep -Seconds 10
}
if (-not $raw) { throw "Nao foi possivel ler AI_JOB_DATABASE_URL da DGX" }

$env:AI_JOB_DATABASE_URL = ($raw -split '=', 2)[1]
if ($env:AI_JOB_DATABASE_URL -notmatch '^postgresql\+psycopg://') {
    throw "URL do banco invalida"
}

Set-Location $project
"[{0}] submit-worker-serve iniciado" -f (Get-Date -Format o) | Out-File -Append -Encoding utf8 $log
& $python -m src.cli apply-submit-serve --interval 30 *>> $log
