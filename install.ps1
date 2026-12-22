# Подключает скиллы и правила из этого репо в ~/.claude через junction:
# правки в репо сразу видны Claude Code, копировать ничего не нужно.
param(
    # Рабочая папка для файлов скиллов вне репозиториев (спеки и тикеты mattpocock-skills, см. rules/agent-skills.md);
    # по умолчанию – рядом с репо.
    [string]$WorkDir = (Join-Path (Split-Path $PSScriptRoot -Parent) "claude-config-work")
)

$ErrorActionPreference = "Stop"
$claudeDir = Join-Path $HOME ".claude"

function Connect-Junction([string]$link, [string]$target, [string]$label) {
    if (Test-Path $link) {
        $existing = Get-Item $link -Force
        if ($existing.LinkType -eq "Junction" -and $existing.Target -contains $target) {
            Write-Host "уже подключен: $label"
            return
        }
        # Чужую папку с тем же именем не трогаем – пусть решает человек.
        Write-Warning "пропущен ${label}: $link уже существует и не ссылается сюда"
        return
    }
    New-Item -ItemType Junction -Path $link -Target $target | Out-Null
    Write-Host "подключен: $label -> $target"
}

# Скиллы – папки, поэтому каждый подключается отдельно и не мешает скиллам из других мест.
$skillsDir = Join-Path $claudeDir "skills"
New-Item -ItemType Directory -Force $skillsDir | Out-Null
foreach ($skill in Get-ChildItem (Join-Path $PSScriptRoot "skills") -Directory) {
    Connect-Junction (Join-Path $skillsDir $skill.Name) $skill.FullName "skills/$($skill.Name)"
}

# Правила – файлы, а junction бывает только на папку: подключается вся папка rules целиком.
# Hard link на файл не годится: git при обновлении пересоздает файл, и ссылка отрывается.
Connect-Junction (Join-Path $claudeDir "rules") (Join-Path $PSScriptRoot "rules") "rules"

# pre-commit проверяет, что .ps1 с кириллицей сохранены с BOM (scripts/Test-Ps1Bom.ps1).
git -C $PSScriptRoot config core.hooksPath githooks

New-Item -ItemType Directory -Force $WorkDir | Out-Null
$WorkDir = (Resolve-Path $WorkDir).Path
[Environment]::SetEnvironmentVariable("CONVEYOR_WORK_DIR", $WorkDir, "User")
Write-Host "CONVEYOR_WORK_DIR = $WorkDir (переменная пользователя; перезапустите Claude Code, чтобы он ее увидел)"

# Подключает хуки из scripts/ в ~/.claude/settings.json, не трогая чужие записи и порядок ключей.
$settingsPath = Join-Path $claudeDir "settings.json"
$scriptsDir = (Join-Path $PSScriptRoot "scripts") -replace '\\', '/'
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    Write-Warning "python не найден в PATH: регистрация хуков в $settingsPath пропущена"
} else {
    $hookSpecs = @(
        @{ event = "PreToolUse"; matcher = "Bash|PowerShell"; marker = "Test-StagedMojibake.ps1"; command = "powershell -NoProfile -ExecutionPolicy Bypass -File $scriptsDir/Test-StagedMojibake.ps1"; timeout = 15 }
        @{ event = "PreToolUse"; matcher = "Bash|PowerShell"; marker = "Test-PushSelfReview.ps1"; command = "powershell -NoProfile -ExecutionPolicy Bypass -File $scriptsDir/Test-PushSelfReview.ps1"; timeout = 15 }
        @{ event = "PreToolUse"; matcher = "*"; marker = "check_claude_overage.py"; command = "python $scriptsDir/check_claude_overage.py"; timeout = 5 }
        @{ event = "UserPromptSubmit"; matcher = $null; marker = "check_claude_overage.py"; command = "python $scriptsDir/check_claude_overage.py"; timeout = 5 }
        @{ event = "Stop"; matcher = $null; marker = "Test-RootLinks.ps1"; command = "powershell -NoProfile -ExecutionPolicy Bypass -File $scriptsDir/Test-RootLinks.ps1"; timeout = 15 }
        @{ event = "Stop"; matcher = $null; marker = "Test-DeferralReply.ps1"; command = "powershell -NoProfile -ExecutionPolicy Bypass -File $scriptsDir/Test-DeferralReply.ps1"; timeout = 15 }
    ) | ConvertTo-Json -Compress

    $pyScript = @'
import json, os, pathlib, sys

settings_path = pathlib.Path(sys.argv[1])
specs = json.loads(os.environ["CLAUDE_HOOK_SPECS"])

if settings_path.exists():
    data = json.loads(settings_path.read_text(encoding="utf-8"))
else:
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    data = {}

hooks = data.setdefault("hooks", {})
changed = False

for spec in specs:
    event = spec["event"]
    matcher = spec.get("matcher")
    marker = spec["marker"]
    command = spec["command"]
    timeout = spec["timeout"]

    groups = hooks.setdefault(event, [])
    target_group = None
    for grp in groups:
        if isinstance(grp, dict) and grp.get("matcher") == matcher:
            target_group = grp
            break
    if target_group is None:
        target_group = {"hooks": []} if matcher is None else {"matcher": matcher, "hooks": []}
        groups.append(target_group)
        changed = True

    entries = target_group.setdefault("hooks", [])
    existing = next(
        (e for e in entries if isinstance(e, dict) and marker in str(e.get("command", ""))),
        None,
    )
    if existing is not None:
        if existing.get("command") != command or existing.get("timeout") != timeout:
            existing["type"] = "command"
            existing["command"] = command
            existing["timeout"] = timeout
            changed = True
            print(f"обновлен хук: {event} ({marker})")
        else:
            print(f"уже подключен хук: {event} ({marker})")
    else:
        entries.append({"type": "command", "command": command, "timeout": timeout})
        changed = True
        print(f"подключен хук: {event} ({marker})")

if changed:
    settings_path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
'@
    $prevOutputEncoding = $OutputEncoding
    $prevPythonUtf8 = $env:PYTHONUTF8
    $OutputEncoding = New-Object Text.UTF8Encoding $false
    $env:PYTHONUTF8 = "1"
    $env:CLAUDE_HOOK_SPECS = $hookSpecs
    try {
        $pyScript | & $pythonCmd.Source - $settingsPath
    } finally {
        $OutputEncoding = $prevOutputEncoding
        if ($null -eq $prevPythonUtf8) { Remove-Item Env:PYTHONUTF8 -ErrorAction SilentlyContinue } else { $env:PYTHONUTF8 = $prevPythonUtf8 }
        Remove-Item Env:CLAUDE_HOOK_SPECS -ErrorAction SilentlyContinue
    }
    if ($LASTEXITCODE -ne 0) { throw "Не удалось обновить $settingsPath" }
}
