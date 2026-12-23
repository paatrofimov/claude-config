# Добавляет в индекс только выбранные куски незакоммиченного диффа файла: когда в файле рядом со своими
# правками лежат чужие. git add -p интерактивный и агенту недоступен.
# Сначала -List – номера кусков с первой измененной строкой, потом номера своих кусков.
# Пример: .\Stage-OwnHunks.ps1 skills\x\SKILL.md -List; .\Stage-OwnHunks.ps1 skills\x\SKILL.md 1,2
[CmdletBinding(PositionalBinding = $false)]
param(
	[Parameter(Mandatory, Position = 0)][string]$File,
	# Строкой тоже: powershell -File передает «1,2» одной строкой, а «1 2» – двумя аргументами
	[Parameter(Position = 1, ValueFromRemainingArguments)][string[]]$Hunks,
	[switch]$List,
	[string]$Repo = (Get-Location).Path
)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
# Иначе git на файлах с LF при autocrlf пишет в stderr «LF will be replaced by CRLF», и при Stop это ошибка
$env:GIT_CONFIG_COUNT = "1"
$env:GIT_CONFIG_KEY_0 = "core.safecrlf"
$env:GIT_CONFIG_VALUE_0 = "false"

[int[]]$Hunks = @($Hunks -split '[,\s]+' | Where-Object { $_ })

$diff = @(git -C $Repo -c core.quotepath=false diff --no-color -- $File)
if (-not $diff) { Write-Host "нет незакоммиченных правок: $File"; return }
$starts = @(for ($i = 0; $i -lt $diff.Count; $i++) { if ($diff[$i].StartsWith('@@')) { $i } })
$header = $diff[0..($starts[0] - 1)]

if ($List -or -not $Hunks) {
	for ($n = 0; $n -lt $starts.Count; $n++) {
		$end = if ($n + 1 -lt $starts.Count) { $starts[$n + 1] - 1 } else { $diff.Count - 1 }
		$first = $diff[($starts[$n] + 1)..$end] | Where-Object { $_ -match '^[+-]' } | Select-Object -First 1
		"{0}: {1}  {2}" -f ($n + 1), ($diff[$starts[$n]] -replace '^(@@[^@]*@@).*', '$1'), $first
	}
	return
}

$body = foreach ($n in $Hunks) {
	if ($n -lt 1 -or $n -gt $starts.Count) { throw "нет куска $n, всего $($starts.Count)" }
	$end = if ($n -lt $starts.Count) { $starts[$n] - 1 } else { $diff.Count - 1 }
	$diff[$starts[$n - 1]..$end]
}
$patch = [IO.Path]::GetTempFileName()
try {
	[IO.File]::WriteAllText($patch, ((@($header) + @($body)) -join "`n") + "`n", (New-Object Text.UTF8Encoding $false))
	git -C $Repo apply --cached --recount $patch
	if ($LASTEXITCODE) { throw "git apply --cached не применил патч" }
}
finally { Remove-Item $patch }
git -C $Repo diff --cached --stat -- $File
