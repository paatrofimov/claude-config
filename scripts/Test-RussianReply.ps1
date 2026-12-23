# Stop-хук: текст ответа должен быть по-русски (rules/general.md). После компакции сводка на английском,
# и модель повторяла ее язык, несмотря на правило и память.
$ErrorActionPreference = "Stop"
[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8

$payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
# Повторный Stop после блокировки не проверяем: иначе ошибочное срабатывание зациклит ход.
if ($payload.stop_hook_active) { exit 0 }
$transcript = [string]$payload.transcript_path
if (-not $transcript -or -not (Test-Path $transcript)) { exit 0 }

$text = $null
$lines = @(Get-Content $transcript -Tail 300 -Encoding UTF8)
for ($i = $lines.Count - 1; $i -ge 0 -and -not $text; $i--) {
    try { $entry = $lines[$i] | ConvertFrom-Json } catch { continue }
    if ($entry.type -ne 'assistant') { continue }
    $blocks = @($entry.message.content | Where-Object { $_.type -eq 'text' })
    if ($blocks) { $text = ($blocks | ForEach-Object { $_.text }) -join "`n" }
}
if (-not $text) { exit 0 }

# Код, идентификаторы и адреса ссылок – не текст ответа.
$prose = $text -replace '(?s)```.*?```', ' ' -replace '`[^`]*`', ' ' -replace '\]\([^)]*\)', ']' -replace 'https?://\S+', ' '
$cyr = [regex]::Matches($prose, '[\p{IsCyrillic}]').Count
$lat = [regex]::Matches($prose, '[A-Za-z]').Count
if ($cyr + $lat -lt 40 -or $lat -le $cyr) { exit 0 }

[Console]::Error.WriteLine("Ответ на английском ($lat латинских букв против $cyr кириллических). Перепиши его целиком по-русски.")
exit 2
