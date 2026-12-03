$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $project

$adbCommand = Get-Command adb.exe -ErrorAction SilentlyContinue
if ($adbCommand) {
    $adbPath = $adbCommand.Source
} else {
    $adbPath = (& python -c 'import adbutils; print(adbutils.adb_path())' 2>$null | Select-Object -Last 1)
}
if (-not (Test-Path -LiteralPath $adbPath -PathType Leaf)) {
    throw 'Không tìm thấy adb.exe. Cài Android SDK Platform-Tools, thêm vào PATH hoặc cài adbutils trước khi build.'
}

$buildPython = Join-Path $project '.venv-build\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $buildPython)) {
    python -m venv (Join-Path $project '.venv-build')
    if ($LASTEXITCODE -ne 0) { throw 'Không tạo được môi trường build riêng.' }
}
& $buildPython -m pip install -r requirements.txt pyinstaller
if ($LASTEXITCODE -ne 0) { throw 'Không cài được các thư viện build.' }

$adbArgs = @('--add-binary', "$adbPath;.")
foreach ($dllName in @('AdbWinApi.dll', 'AdbWinUsbApi.dll')) {
    $dllPath = Join-Path (Split-Path -Parent $adbPath) $dllName
    if (Test-Path -LiteralPath $dllPath -PathType Leaf) {
        $adbArgs += @('--add-binary', "$dllPath;.")
    }
}
& $buildPython -m PyInstaller --noconfirm --clean --onedir --windowed `
    --name TestCheo12 `
    --icon app_icon.ico `
    --add-data 'config.template.yaml;.' `
    @adbArgs `
    --runtime-hook runtime_hook_adb.py `
    --collect-all imagehash `
    --collect-all uiautomator2 `
    --collect-all adbutils `
    app_gui.py
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build thất bại.' }

Copy-Item -LiteralPath 'README.md' -Destination 'dist\TestCheo12\HUONG_DAN.txt' -Force
Copy-Item -LiteralPath 'CHAY_TEST_50_APP.bat' -Destination 'dist\TestCheo12\' -Force
Copy-Item -LiteralPath 'DUNG_TOOL.bat' -Destination 'dist\TestCheo12\' -Force
Write-Host "Đã tạo bản thử tại: $project\dist\TestCheo12\TestCheo12.exe"
