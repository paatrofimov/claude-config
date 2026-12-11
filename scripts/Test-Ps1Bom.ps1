# pre-commit для репозиториев скиллов: .ps1 из индекса с не-ASCII символами должен быть в UTF-8 с BOM.
# Windows PowerShell 5.1 читает файл без BOM как cp1251 и падает на разборе; хук Claude Code, упавший так,
# выходит с кодом 1 и ничего не блокирует. Проверяется файл рабочей копии – он совпадает с индексом,
# если частичного git add не было.
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8

$bad = foreach ($file in git diff --cached --name-only --diff-filter=AM -- '*.ps1') {
	$bytes = [IO.File]::ReadAllBytes((Join-Path (Get-Location) $file))
	$bom = $bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF
	if (-not $bom -and ($bytes | Where-Object { $_ -gt 127 } | Select-Object -First 1)) { $file }
}
if (-not $bad) { exit 0 }

[Console]::Error.WriteLine("Без BOM, а в файле не-ASCII – Windows PowerShell 5.1 его не разберет. Пересохранить в UTF-8 с BOM:")
$bad | ForEach-Object { [Console]::Error.WriteLine("  $_") }
exit 1
