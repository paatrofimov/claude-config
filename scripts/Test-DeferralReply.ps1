# Stop-хук: ответ отдает человеку проверку или решение, которое можно закрыть самому (rules/general.md).
# По истории сессий после таких фраз в половине случаев приходила претензия («ну так дойди», «а ты сам не можешь?»).
$ErrorActionPreference = "Stop"
[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8

$payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
# Повторный Stop после блокировки не проверяем: хук напоминает один раз, решение остается за моделью.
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

# Та же регулярка, что DEFERRAL в scripts/answer_quality_metrics.py.
$pattern = 'не дошли руки|заново не проверял|не уточнял|решаете вы|решать вам|решение за вами|ответ за тобой' +
    '|спросить (у )?владельц|отдать .{0,20}форм-мастеру'
# Цитаты и код – упоминание фразы, а не отговорка: иначе хук ловит пересказ правил и самого себя.
$prose = $text -replace '(?s)```.*?```', ' ' -replace '`[^`]*`', ' ' -replace '«[^»]*»', ' '
$found = [regex]::Match($prose, $pattern, 'IgnoreCase')
if (-not $found.Success) { exit 0 }

[Console]::Error.WriteLine(("В ответе «{0}»: проверка или решение уходит человеку. Если это можно закрыть самому " +
    "(код, тест, запуск, данные) – сделай и перепиши ответ. Если нельзя – назови, что мешает, и дай свою " +
    "рекомендацию.") -f $found.Value)
exit 2
