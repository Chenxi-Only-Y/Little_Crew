param(
    [string]$Wheelhouse,
    [switch]$SkipFrontend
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
        if (!(Test-Path -LiteralPath (Join-Path $frontend 'node_modules/vite'))) {
            Run-Checked { npm --prefix $frontend ci }
        }
        Run-Checked { npm --prefix $frontend run build }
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
    Run-Checked {
        & $python -m PyInstaller --windowed --noupx --name LittleCrew --icon $icon --paths (Join-Path $repo 'src') `
            --specpath $specs --workpath (Join-Path $build 'work') --distpath $release `
            --collect-data webview --collect-data pythonnet --collect-data clr_loader `
            --hidden-import webview.platforms.winforms --hidden-import webview.platforms.edgechromium `
            --collect-submodules little_crew.agent.roles `
            --collect-submodules little_crew.runtime.workflow_engines `
            --add-data "$web;workbench" --add-data "$icon;workbench" `
            --add-data "$(Join-Path $repo 'contracts');contracts" `
            --add-data "$(Join-Path $repo 'assets/demo');assets/demo" `
            --add-data "$(Join-Path $runtime 'ir/ir.schema.json');little_crew/ir" `
            --add-data "$(Join-Path $runtime 'runtime/blender/render_previs_simple.py');little_crew/runtime/blender" `
            --add-data "$(Join-Path $repo 'LICENSE');." `
            (Join-Path $runtime 'desktop/__main__.py')
    }

    $application = Join-Path $release 'LittleCrew'
    $archive = Join-Path $release 'LittleCrew-Windows-x64.zip'
    Compress-Archive -LiteralPath $application -DestinationPath $archive
    Write-Output $archive
} finally {
    $env:PYINSTALLER_CONFIG_DIR = $previousPyInstallerConfig
    Pop-Location
}
