<#
Пушит текущую ветку, только если на сервере нет коммитов, которых нет в HEAD: ветку могли перебазировать
из другого треда или кнопкой GitLab, и обычный пуш отклонят. Тогда печатает, как серверные коммиты
соотносятся со своими (range-diff), и ничего не пушит.
Запуск – из карточки terminal_propose: powershell -NoProfile -File <путь>\Push-Branch.ps1 [-Repo <worktree>]
#>
param([string]$Repo = (Get-Location).Path)
# Не Stop: git пишет прогресс в stderr, и PowerShell 5.1 при Stop принимает его за ошибку. Итог – по кодам выхода
$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [Text.Encoding]::UTF8

$branch = git -C $Repo rev-parse --abbrev-ref HEAD
if ($branch -eq "HEAD") { Write-Host "HEAD не на ветке"; exit 1 }
git -C $Repo fetch origin $branch 2>$null
$remote = git -C $Repo rev-parse --verify --quiet "origin/$branch"
if ($remote) {
    if ($remote -eq (git -C $Repo rev-parse HEAD)) { Write-Host "На сервере уже $($remote.Substring(0, 11)), пушить нечего"; exit 0 }
    git -C $Repo merge-base --is-ancestor "origin/$branch" HEAD
    if ($LASTEXITCODE -ne 0) {
        $base = git -C $Repo merge-base "origin/$branch" HEAD
        Write-Host "Ветку на сервере переписали: origin/$branch не предок HEAD. Пуш отменен. Коммиты сервера и свои:"
        git -C $Repo --no-pager range-diff --no-color "$base..origin/$branch" "$base..HEAD"
        Write-Host "Свои новые коммиты перенести: git rebase --onto origin/$branch <последний общий по содержимому коммит>"
        exit 1
    }
}

# Проверка типов, как в CI: Playwright и прочие раннеры транспилируют TS без нее, и ошибка видна только в пайплайне
$default = (git -C $Repo symbolic-ref --short refs/remotes/origin/HEAD 2>$null) -replace '^origin/', ''
if (-not $default) { $default = "master" }
$tsChanged = git -C $Repo diff --name-only "origin/$default...HEAD" | Where-Object { $_ -match '\.tsx?$' }
$pkg = Join-Path $Repo "package.json"
if ($tsChanged -and (Test-Path $pkg) -and (Get-Content $pkg -Raw | ConvertFrom-Json).scripts.verify) {
    Push-Location $Repo
    try {
        # Устаревшие node_modules (скопированы из основного checkout до ребейза) дают ошибки, которых нет в CI
        npm ls --depth=0 *> $null
        if ($LASTEXITCODE -ne 0) { Write-Host "node_modules не совпадают с package-lock.json (npm ls --depth=0) – npm ci, затем снова"; exit 1 }
        Write-Host "npm run verify (около минуты)..."
        npm run verify --silent
        if ($LASTEXITCODE -ne 0) { Write-Host "Проверка типов не прошла, пуш отменен"; exit 1 }
    }
    finally { Pop-Location }
}
git -C $Repo push origin HEAD
exit $LASTEXITCODE
