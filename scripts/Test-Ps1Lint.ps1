# pre-commit для репозиториев скиллов: PSScriptAnalyzer по .ps1 из индекса, уровни Error и Warning.
# Ловит ошибки, которые PowerShell молча пропускает: присваивание автоматическим переменным ($args, $input),
# сравнение с $null не с той стороны, алиасы. Write-Host и имена во множественном числе в скриптах-хуках допустимы.
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8

$files = @(git diff --cached --name-only --diff-filter=AM -- '*.ps1')
if ($files.Count -eq 0) { exit 0 }
if (-not (Get-Module -ListAvailable PSScriptAnalyzer)) {
	[Console]::Error.WriteLine("PSScriptAnalyzer не установлен, .ps1 не проверены: Install-Module PSScriptAnalyzer -Scope CurrentUser")
	exit 0
}

$excluded = 'PSAvoidUsingWriteHost', 'PSUseSingularNouns'
$found = foreach ($file in $files) {
	Invoke-ScriptAnalyzer -Path (Join-Path (Get-Location) $file) -Severity Error, Warning -ExcludeRule $excluded |
		ForEach-Object { "  ${file}:$($_.Line) $($_.RuleName): $($_.Message)" }
}
if (-not $found) { exit 0 }

[Console]::Error.WriteLine("PSScriptAnalyzer нашел проблемы в .ps1 из индекса:")
$found | ForEach-Object { [Console]::Error.WriteLine($_) }
exit 1