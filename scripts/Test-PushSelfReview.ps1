# PreToolUse-хук для Bash и PowerShell: git push ветки, которая не основная, проходит, только если в команде
# есть метка `self-review-ok=<SHA>` и SHA совпадает с HEAD. Метку агент ставит после чек-листа self-review
# на этом HEAD (скилл mr-self-review): иначе правки по ревью уходят без проверки диффа.
# Репозиторий – из `git -C <путь>` или первого `cd <путь>` в команде, как в Test-StagedMojibake.ps1.
$ErrorActionPreference = "Stop"
[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8

$payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
$command = [string]$payload.tool_input.command
# push – отдельным словом: `pre-push` в пути или фильтре в той же команде не пуш. Push-Branch.ps1 тоже пушит.
# Here-string и heredoc – текст, который пишется в файл, а не выполняется
$scan = $command -replace "(?s)@'.*?'@|@`".*?`"@|<<-?\s*['`"]?(\w+)['`"]?.*?\n\1\b", ''
if ($scan -notmatch 'git\b[^;&|]*(?<![-\w./\\])push\b|(?:-File|&)\s*["'']?[^\s"'';|]*Push-Branch\.ps1') { exit 0 }

$repo = [string]$payload.cwd
if ($command -match 'git\s+-C\s+["'']?([^"'';&|\s]+)') { $repo = $Matches[1] }
elseif ($command -match '(?:^|[;&]\s*)cd\s+(?:/d\s+)?["'']?([^"'';&|]+?)["'']?\s*(?:;|&&|$)') { $repo = $Matches[1].Trim() }
if ($repo -match '^/([a-z])/(.*)$') { $repo = "$($Matches[1]):/$($Matches[2])" }
if (-not (Test-Path $repo)) { exit 0 }

$branch = git -C $repo branch --show-current 2>$null
if (-not $branch -or $branch -in 'main', 'master') { exit 0 }
$head = git -C $repo rev-parse HEAD 2>$null
if (-not $head) { exit 0 }

if ($command -match 'self-review-ok=([0-9a-f]{7,40})' -and $head.StartsWith($Matches[1])) { exit 0 }

[Console]::Error.WriteLine(
	"Пуш ветки $branch без чек-листа self-review на HEAD $($head.Substring(0, 11)). Пройди чек-лист " +
	"(скилл mr-self-review, раздел «Чек-лист self-review диффа») на этом HEAD, назови SHA в ответе и повтори пуш " +
	"с комментарием в конце команды: # self-review-ok=$($head.Substring(0, 11))")
exit 2
