@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
powershell.exe -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$dir = if ($env:BILI_SHORTCUT_DIR) { $env:BILI_SHORTCUT_DIR } else { [Environment]::GetFolderPath('DesktopDirectory') };" ^
  "$shell = New-Object -ComObject WScript.Shell;" ^
  "foreach ($verb in @('启动', '停止')) {" ^
  "  $target = (Resolve-Path -LiteralPath ($verb + '工作台.cmd')).Path;" ^
  "  $path = Join-Path $dir ($verb + ' BiliStudyDesk.lnk');" ^
  "  if (Test-Path -LiteralPath $path) { Write-Host ('已保留现有快捷方式  ' + $path); continue };" ^
  "  $link = $shell.CreateShortcut($path);" ^
  "  $link.TargetPath = $target; $link.WorkingDirectory = (Get-Location).Path;" ^
  "  $link.Description = $verb + ' B站字幕与 AI 笔记工作台';" ^
  "  $link.IconLocation = if ($verb -eq '启动') { 'shell32.dll,70' } else { 'shell32.dll,131' };" ^
  "  $link.Save(); Write-Host ('已创建  ' + $path)" ^
  "}"
if errorlevel 1 (
    echo 快捷方式创建失败，可直接双击项目中的启动和停止脚本。
    pause
    exit /b 1
)
exit /b 0
