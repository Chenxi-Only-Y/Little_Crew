param(
    [Parameter(Mandatory)][ValidatePattern('^\d{8}-\d{6}-[0-9a-f]{8}$')][string]$BuildId
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$build = Join-Path $repo 'outputs/_desktop-build'
$config = Get-Content -LiteralPath (Join-Path $build 'auto-install.json') -Encoding UTF8 -Raw | ConvertFrom-Json
$pin = Get-Content -LiteralPath (Join-Path $build 'update-pin.json') -Raw | ConvertFrom-Json
$release = Join-Path $repo "outputs/desktop/$BuildId"
$archive = Join-Path $release 'LittleCrew-Windows-x64.zip'
$updater = Join-Path $release 'LittleCrewUpdate.exe'
if ($config.workspace -ne $repo -or $config.installDir -notmatch '^[A-Za-z]:[\\/]' -or
    [int]$config.port -lt 1 -or [int]$config.port -gt 65535) { throw 'Check the local desktop install configuration.' }
$target = (Resolve-Path -LiteralPath $config.installDir).Path
$exe = Join-Path $target 'LittleCrew.exe'
$stamp = Join-Path $target '_internal/desktop-build.txt'
if ($target -ne $config.installDir -or $target -eq $repo -or
    ((Get-Item -LiteralPath $target).Attributes -band [IO.FileAttributes]::ReparsePoint) -or
    !(Test-Path -LiteralPath $exe -PathType Leaf) -or !(Test-Path -LiteralPath $stamp -PathType Leaf)) {
    throw 'Auto-install requires an existing LittleCrew desktop installation.'
}
if ($pin.build -ne $BuildId -or !(Test-Path -LiteralPath $updater -PathType Leaf) -or
    (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $pin.sha256) {
    throw 'Build or archive changed. Local install skipped.'
}

$clients = @(Get-CimInstance -ClassName Win32_Process -Filter "Name='LittleCrew.exe' OR Name='LittleCrewMCP.exe'" |
    Where-Object { $_.ExecutablePath -eq $exe -or $_.ExecutablePath -eq (Join-Path $target 'LittleCrewMCP.exe') })
$reopen = $false
if ($clients.Count) {
    $client = $clients[0]
    $workspaceArg = '--workspace-root\s+"?' + [regex]::Escape($repo) + '"?(?:\s|$)'
    if ($clients.Count -ne 1 -or $client.ExecutablePath -ne $exe -or
        $client.CommandLine -notmatch $workspaceArg -or $client.CommandLine -match '--(web-root|smoke-test|restore-archive)' -or
        ($client.CommandLine -match '--port[ =]+(\d+)' -and [int]$Matches[1] -ne [int]$config.port)) {
        throw 'Close other LittleCrew clients before updating. The verified build is ready.'
    }
    $window = Get-Process -Id $client.ProcessId
    # The normal close handler vetoes shutdown when a production or director job is active.
    if ($window.Path -ne $exe -or !$window.CloseMainWindow() -or !$window.WaitForExit(15000)) {
        throw 'The app is still busy or declined to close. No processes were terminated.'
    }
    $reopen = $true
}

try {
    & $updater --install-dir $target
    if ($LASTEXITCODE -ne 0 -or (Get-Content -LiteralPath $stamp -Raw).Trim() -ne $BuildId) {
        throw 'Local update did not complete. Check the updater output.'
    }
    Write-Output "Installed $BuildId in $target"
    $python = Join-Path $build 'venv/Scripts/python.exe'
    if (Test-Path -LiteralPath $python -PathType Leaf) {
        & $python -I -B (Join-Path $PSScriptRoot 'refresh_extensions.py') $release $target
        if ($LASTEXITCODE -ne 0) { Write-Warning 'Check enabled extensions in Settings.' }
    }
} finally {
    if ($reopen -and (Test-Path -LiteralPath $exe -PathType Leaf)) {
        $arguments = '--workspace-root "' + $repo + '" --port ' + [int]$config.port
        Start-Process -FilePath $exe -ArgumentList $arguments -WorkingDirectory $repo
    }
}
