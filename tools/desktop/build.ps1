param(
    [string]$Wheelhouse,
    [string]$NpmCli,
    [switch]$SkipFrontend,
    [switch]$PackageOnly
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$build = Join-Path $repo 'outputs/_desktop-build'
$frontend = Join-Path $repo 'frontend'
$releaseId = (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + ([Guid]::NewGuid().ToString('N').Substring(0, 8))
$release = Join-Path $repo "outputs/desktop/$releaseId"
New-Item -ItemType Directory -Path $build, $release -Force | Out-Null

function Run-Checked([scriptblock]$Command) {
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "Command failed with exit code $LASTEXITCODE" }
}

$previousPyInstallerConfig = $env:PYINSTALLER_CONFIG_DIR
$env:PYINSTALLER_CONFIG_DIR = Join-Path $build 'cache'
Push-Location $repo
try {
    if (!$SkipFrontend) {
        if (!(Test-Path -LiteralPath (Join-Path $frontend 'node_modules/vite')) -or
            !(Test-Path -LiteralPath (Join-Path $frontend 'node_modules/typescript/bin/tsc'))) {
            if ($NpmCli) {
                Run-Checked { node (Resolve-Path -LiteralPath $NpmCli).Path --prefix $frontend ci }
            } else {
                Run-Checked { npm --prefix $frontend ci }
            }
        }
        Push-Location $frontend
        try {
            Run-Checked { node node_modules/typescript/bin/tsc --noEmit }
            Run-Checked { node node_modules/vite/bin/vite.js build }
        } finally {
            Pop-Location
        }
    }
    $web = Join-Path $frontend 'dist'
    if (!(Test-Path -LiteralPath (Join-Path $web 'index.html'))) { throw 'Build frontend/dist first.' }

    $environment = Join-Path $build 'venv'
    $python = Join-Path $environment 'Scripts/python.exe'
    if (!(Test-Path -LiteralPath $python)) { Run-Checked { python -m venv $environment } }
    $packageOptions = @('--disable-pip-version-check', '--no-cache-dir')
    if ($Wheelhouse) {
        $packageOptions += @('--no-index', '--find-links', (Resolve-Path $Wheelhouse).Path)
    }
    Run-Checked { & $python -m pip install @packageOptions setuptools wheel }
    Run-Checked { & $python -m pip install @packageOptions --no-build-isolation -r (Join-Path $PSScriptRoot 'requirements.txt') }

    $icon = Join-Path $build 'little-crew.ico'
    $mark = Join-Path $frontend 'public/little-crew-mark.png'
    Run-Checked { & $python -c 'import sys; from PIL import Image; Image.open(sys.argv[1]).save(sys.argv[2], sizes=[(32,32),(48,48),(64,64),(128,128),(256,256)])' $mark $icon }
    $specs = Join-Path $build 'specs'
    New-Item -ItemType Directory -Path $specs -Force | Out-Null
    $runtime = Join-Path $repo 'src/little_crew'
    $stamp = Join-Path $build 'desktop-build.txt'
    [IO.File]::WriteAllText($stamp, $releaseId, [Text.Encoding]::ASCII)
    $pin = Join-Path $build 'blender-plugin.sha256'
    $comfyPin = Join-Path $build 'comfy-plugin.sha256'
    Run-Checked { & $python (Join-Path $PSScriptRoot 'pack_comfy.py') (Join-Path $release 'LittleCrew-ComfyUI.zip') $comfyPin }
    $filmPin = Join-Path $build 'openfilm-plugin.sha256'
    Run-Checked { & $python (Join-Path $PSScriptRoot 'pack_openfilm.py') (Join-Path $release 'LittleCrew-OpenFilm.zip') $filmPin }
    Run-Checked { & $python (Join-Path $PSScriptRoot 'pack_previs.py') (Join-Path $release 'LittleCrew-Blender.zip') $pin }
    Run-Checked {
        & $python -m PyInstaller --windowed --noupx --name LittleCrew --icon $icon --paths (Join-Path $repo 'src') `
            --specpath $specs --workpath (Join-Path $build 'work') --distpath $release `
            --collect-data webview --collect-data pythonnet --collect-data clr_loader `
            --hidden-import webview.platforms.winforms --hidden-import webview.platforms.edgechromium `
            --collect-submodules little_crew.agent.roles `
            --collect-submodules little_crew.runtime.workflow_engines `
            --add-data "$stamp;." --add-data "$web;workbench" --add-data "$icon;workbench" `
            --add-data "$(Join-Path $repo 'contracts');contracts" `
            --add-data "$(Join-Path $repo 'assets/demo');assets/demo" `
            --add-data "$(Join-Path $runtime 'ir/ir.schema.json');little_crew/ir" `
            --exclude-module little_crew.runtime.blender_live --exclude-module little_crew.agent.roles.previs --exclude-module little_crew.runtime.workflow_engines.previs `
            --collect-submodules websockets.sync --add-data "$pin;." --add-data "$filmPin;." --add-data "$comfyPin;." --hidden-import webbrowser --hidden-import PIL.ImageChops --hidden-import PIL.ImageStat --hidden-import wave `
            --add-data "$(Join-Path $repo 'LICENSE');." `
            (Join-Path $runtime 'desktop/__main__.py')
    }

    $application = Join-Path $release 'LittleCrew'
    # The windowed host has no stdio streams. Harnesses start this console sidecar directly.
    Run-Checked {
        & $python -m PyInstaller --console --onefile --noupx --name LittleCrewMCP --icon $icon --paths (Join-Path $repo 'src') `
            --specpath $specs --workpath (Join-Path $build 'work') --distpath $application `
            --add-data "$(Join-Path $repo 'contracts');contracts" `
            --add-data "$(Join-Path $runtime 'ir/ir.schema.json');little_crew/ir" `
            (Join-Path $runtime 'cli/director_mcp.py')
    }
    $archive = Join-Path $release 'LittleCrew-Windows-x64.zip'
    foreach ($skill in @('character-design', 'character-four-view')) {
        Run-Checked {
            & $python -c 'import sys, shutil; shutil.make_archive(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4])' `
                (Join-Path $release $skill) zip (Join-Path $repo 'contracts/skills') $skill
        }
    }
    Run-Checked {
        & $python -c 'import sys, shutil; shutil.make_archive(sys.argv[1][:-4], sys.argv[2], sys.argv[3], sys.argv[4])' $archive zip $release LittleCrew
    }
    $updatePin = Join-Path $build 'update-pin.json'
    $metadata = @{
        build = $releaseId
        sha256 = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
        bytes = (Get-Item -LiteralPath $archive).Length
    } | ConvertTo-Json -Compress
    [IO.File]::WriteAllText($updatePin, $metadata, [Text.Encoding]::ASCII)
    Run-Checked {
        & $python -m PyInstaller --console --onefile --noupx --name LittleCrewUpdate --icon $icon `
            --specpath $specs --workpath (Join-Path $build 'work') --distpath $release `
            --add-data "$updatePin;." (Join-Path $runtime 'desktop/update.py')
    }
    $updater = Join-Path $release 'LittleCrewUpdate.exe'
    Run-Checked { & $updater --install-dir $application --check }
    if (!$PackageOnly -and (Test-Path -LiteralPath (Join-Path $build 'auto-install.json') -PathType Leaf)) {
        & (Join-Path $PSScriptRoot 'install-local.ps1') -BuildId $releaseId
    }
    Write-Output $updater
    Write-Output $archive
} finally {
    $env:PYINSTALLER_CONFIG_DIR = $previousPyInstallerConfig
    Pop-Location
}
