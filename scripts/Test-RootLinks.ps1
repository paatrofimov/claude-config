# Stop-хук: последний текст ответа не должен содержать markdown-ссылок на корень сайта (`](https://github.com/)`) –
# это заглушка вместо ссылки на файл, а правило в rules/general.md требует рабочую ссылку в один клик.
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

$roots = [regex]::Matches($text, '\]\((https?://[^/\s)]+/?)\)') | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique
if (-not $roots) { exit 0 }

[Console]::Error.WriteLine(
    "В ответе ссылка на корень сайта вместо файла: $($roots -join ', '). Замени на ссылку на конкретный файл " +
    "(GitLab/GitHub blob по полному запушенному SHA) или дай путь текстом, если файл не запушен.")
exit 2
