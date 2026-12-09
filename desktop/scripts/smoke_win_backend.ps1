# Check that a packaged Windows app's backend sidecar starts and serves the API.
#
# The Windows counterpart of smoke_mac_backend.sh: run the frozen backend from
# the unpacked build against a throwaway data dir, the same way backend.js spawns
# it, and fail unless /api/health answers 200 in time. On failure, print the
# backend's output.
#
# Usage: smoke_win_backend.ps1 -Backend <path\to\job-applier-backend.exe> -Port <port>
param(
	[Parameter(Mandatory)][string]$Backend,
	[Parameter(Mandatory)][int]$Port,
	# The first start of a freshly written exe is slow while Defender scans it.
	[int]$TimeoutSeconds = 120
)
$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath $Backend -PathType Leaf)) {
	Write-Output "::error::No backend at $Backend"
	exit 1
}

$dataDir = Join-Path ([IO.Path]::GetTempPath()) "job-applier-smoke-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $dataDir | Out-Null
$stdout = Join-Path $dataDir 'stdout.log'
$stderr = Join-Path $dataDir 'stderr.log'

$env:JOB_APPLIER_API_PORT = "$Port"
$env:JOB_APPLIER_DATA_DIR = $dataDir
$proc = Start-Process -FilePath $Backend -PassThru -NoNewWindow `
	-RedirectStandardOutput $stdout -RedirectStandardError $stderr
# Without reading the handle now, ExitCode is empty once the process has exited.
$null = $proc.Handle

$healthy = $false
$lastError = $null
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
while ((Get-Date) -lt $deadline) {
	try {
		$response = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 `
			-Uri "http://127.0.0.1:$Port/api/health"
		if ($response.StatusCode -eq 200) {
			$healthy = $true
			break
		}
	} catch {
		# Usually not listening yet; kept in case it never gets healthy.
		$lastError = $_.Exception.Message
	}
	if ($proc.HasExited) { break }
	Start-Sleep -Seconds 1
}

$exited = $proc.HasExited
if (-not $exited) {
	# It can still exit on its own between the check and the stop.
	Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
}
$proc.WaitForExit(10000) | Out-Null

if ($healthy) {
	Write-Output "Windows backend serves /api/health"
} else {
	foreach ($log in @($stdout, $stderr)) {
		Write-Output "----- $(Split-Path -Leaf $log) -----"
		if (Test-Path -LiteralPath $log) { Get-Content -LiteralPath $log }
	}
	if ($exited) {
		Write-Output "::error::Windows backend exited with code $($proc.ExitCode) before answering /api/health"
	} else {
		Write-Output "::error::Windows backend did not answer /api/health within $TimeoutSeconds s (last error: $lastError)"
	}
}

Remove-Item -LiteralPath $dataDir -Recurse -Force -ErrorAction SilentlyContinue
if (-not $healthy) { exit 1 }
