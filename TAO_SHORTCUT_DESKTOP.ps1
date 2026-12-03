$ErrorActionPreference = 'Stop'
$proj = Split-Path -Parent $MyInvocation.MyCommand.Path
$desk = [Environment]::GetFolderPath('Desktop')
$ws = New-Object -ComObject WScript.Shell

$s = $ws.CreateShortcut((Join-Path $desk 'Test Cheo 50 App.lnk'))
$s.TargetPath = Join-Path $proj 'CHAY_TEST_50_APP.bat'
$s.WorkingDirectory = $proj
$s.IconLocation = (Join-Path $proj 'app_icon.ico') + ',0'
$s.Description = 'Cam dien thoai roi bam de tu dong test du 50 app'
$s.Save()

$s2 = $ws.CreateShortcut((Join-Path $desk 'Dung Tool Test Cheo.lnk'))
$s2.TargetPath = Join-Path $proj 'DUNG_TOOL.bat'
$s2.WorkingDirectory = $proj
$s2.IconLocation = "$env:SystemRoot\System32\imageres.dll,93"
$s2.Description = 'Dung tool test cheo an toan'
$s2.Save()

Write-Output "Da tao shortcut tren Desktop: $desk"
