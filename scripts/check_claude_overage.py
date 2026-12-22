"""Claude Code hook: detects when the Claude subscription window is exhausted
(overage / paid usage credits) and blocks regular work so the agent hands off
to a child bb thread on Antigravity instead of burning paid credits silently.

Signals (local, zero network calls):
  1. bb SQLite DB (<BB_DATA_DIR>/bb.db or ~/.bb/bb.db), table `events`,
     type = 'provider/rateLimits/updated' (real-time event emitted by Claude
     Code Agent SDK as soon as a subscription window hits 'blocked' and
     switches to overage).
  2. Claude local usage cache (<CLAUDE_CONFIG_DIR>/.claude.json or
     ~/.claude.json), field `cachedUsageUtilization` (five_hour / seven_day
     utilization >= 100 with resets_at in the future). Also used to clear a
     stale bb.db event if a newer usage fetch shows the window below 95%.

Hook events:
  - PreToolUse (matcher "*"): allows only handoff actions (Write/Edit inside
    thread-storage, single-command `bb thread create|spawn` or `bb status`);
    blocks everything else with exit code 2 and handoff instructions on stderr.
  - UserPromptSubmit: injects `additionalContext` on stdout (exit 0) so Claude
    immediately performs the handoff instead of attempting regular work.

Escape hatch: set CLAUDE_ALLOW_OVERAGE=1 to bypass the check.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import sqlite3
import sys
import time
from typing import Any

# Fallback window for a blocked event that carries no resetsAtMs.
MAX_AGE_WITHOUT_RESET_MS = 30 * 60 * 1000
# Look back 7 days of active Claude threads in bb.db (covers 5h and 7d windows).
THREAD_LOOKBACK_MS = 7 * 24 * 3600 * 1000
# If a newer cachedUsageUtilization fetch reports utilization below this
# threshold for the same window, treat the older bb.db blocked event as cleared.
CLEARED_UTILIZATION_THRESHOLD = 95.0

WINDOW_LABELS = {
    "five_hour": "5-часовое окно",
    "seven_day": "недельный лимит",
    "seven_day_opus": "недельный лимит Opus",
    "seven_day_sonnet": "недельный лимит Sonnet",
    "seven_day_overage_included": "недельный лимит",
}

FORBIDDEN_SHELL_RE = re.compile(r"[;|&`<>]|\$\(")
ALLOWED_BB_CMD_RE = re.compile(
    r"""^(?:
        bb(?:\.exe)?
        | ["']?\$env:BB_CLI["']?
        | ["']?\$BB_CLI["']?
        | ["'][^"']*[/\\]bb(?:\.exe)?["']
        | [^\s"']*[/\\]bb(?:\.exe)?
    )\s+(?:
        thread\s+(?:create|spawn)(?:\s+|$)
        | status(?:\s+--json)?\s*$
    )""",
    re.IGNORECASE | re.VERBOSE,
)


def parse_iso_to_ms(value: Any) -> int | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return int(dt.timestamp() * 1000)


def read_claude_usage_cache(claude_json_path: pathlib.Path) -> dict[str, Any] | None:
    if not claude_json_path.is_file():
        return None
    try:
        raw = claude_json_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    cu = data.get("cachedUsageUtilization")
    return cu if isinstance(cu, dict) else None


def get_cached_window_pct(
    usage_cache: dict[str, Any] | None, window_key: str
) -> tuple[int | None, float | None]:
    if not isinstance(usage_cache, dict):
        return None, None
    fetched_at = usage_cache.get("fetchedAtMs")
    fetched_at_ms = int(fetched_at) if isinstance(fetched_at, (int, float)) else None
    util = usage_cache.get("utilization")
    if not isinstance(util, dict):
        return fetched_at_ms, None
    win = util.get(window_key)
    if not isinstance(win, dict):
        return fetched_at_ms, None
    pct = win.get("utilization_precise")
    if not isinstance(pct, (int, float)):
        pct = win.get("utilization")
    return fetched_at_ms, float(pct) if isinstance(pct, (int, float)) else None


def detect_from_bb_db(
    db_path: pathlib.Path, now_ms: int
) -> dict[str, Any] | None:
    if not db_path.is_file():
        return None
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    rows: list[tuple[Any, Any]] = []
    try:
        con = sqlite3.connect(uri, uri=True, timeout=0.3)
        try:
            cur = con.cursor()
            cutoff_ms = now_ms - THREAD_LOOKBACK_MS
            try:
                rows = cur.execute(
                    """
                    SELECT e.created_at, e.data
                    FROM threads t
                    CROSS JOIN events e ON e.thread_id = t.id
                    WHERE t.provider_id = 'claude-code'
                      AND t.updated_at >= ?
                      AND e.type = 'provider/rateLimits/updated'
                    ORDER BY e.created_at DESC
                    LIMIT 20
                    """,
                    (cutoff_ms,),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = cur.execute(
                    """
                    SELECT created_at, data
                    FROM events
                    WHERE type = 'provider/rateLimits/updated'
                    ORDER BY created_at DESC
                    LIMIT 20
                    """
                ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None

    seen_windows: set[str] = set()
    active: list[dict[str, Any]] = []
    for created_at, raw_data in rows:
        try:
            payload = json.loads(raw_data) if isinstance(raw_data, str) else {}
        except ValueError:
            continue
        rl = payload.get("rateLimits")
        if not isinstance(rl, dict) or rl.get("providerId") != "claude-code":
            continue

        created_ms = int(created_at) if isinstance(created_at, (int, float)) else 0
        overage_status = rl.get("overageStatus")
        windows = rl.get("windows")
        if not isinstance(windows, list):
            continue

        for win in windows:
            if not isinstance(win, dict):
                continue
            key = win.get("providerKey") or rl.get("reachedReason") or "unknown"
            if key in seen_windows:
                continue
            seen_windows.add(key)

            if win.get("status") != "blocked":
                continue

            resets_at = win.get("resetsAtMs")
            resets_at_ms = int(resets_at) if isinstance(resets_at, (int, float)) else None
            if resets_at_ms is not None:
                if resets_at_ms <= now_ms:
                    continue
            elif now_ms - created_ms > MAX_AGE_WITHOUT_RESET_MS:
                continue

            active.append(
                {
                    "source": "bb.db",
                    "window_key": str(key),
                    "label": WINDOW_LABELS.get(str(key), win.get("label") or str(key)),
                    "resets_at_ms": resets_at_ms,
                    "overage_status": overage_status,
                    "overage_active": overage_status in ("allowed", "warning"),
                    "observed_at_ms": created_ms,
                }
            )

    if not active:
        return None
    # Prefer a window where overage is explicitly active.
    for item in active:
        if item["overage_active"]:
            return item
    return active[0]


def detect_from_claude_json(
    usage_cache: dict[str, Any] | None, now_ms: int
) -> dict[str, Any] | None:
    if not isinstance(usage_cache, dict):
        return None
    util = usage_cache.get("utilization")
    if not isinstance(util, dict):
        return None

    extra = util.get("extra_usage")
    extra_enabled = bool(isinstance(extra, dict) and extra.get("is_enabled"))
    fetched_at = usage_cache.get("fetchedAtMs")
    fetched_ms = int(fetched_at) if isinstance(fetched_at, (int, float)) else 0

    for key in ("five_hour", "seven_day"):
        win = util.get(key)
        if not isinstance(win, dict):
            continue
        pct = win.get("utilization_precise")
        if not isinstance(pct, (int, float)):
            pct = win.get("utilization")
        if not isinstance(pct, (int, float)) or pct < 100:
            continue
        resets_at_ms = parse_iso_to_ms(win.get("resets_at"))
        if resets_at_ms is None or resets_at_ms <= now_ms:
            continue
        return {
            "source": "claude.json",
            "window_key": key,
            "label": WINDOW_LABELS.get(key, key),
            "resets_at_ms": resets_at_ms,
            "overage_status": "allowed" if extra_enabled else None,
            "overage_active": extra_enabled,
            "observed_at_ms": fetched_ms,
        }
    return None


def detect_overage(
    *,
    bb_db_path: pathlib.Path,
    claude_json_path: pathlib.Path,
    now_ms: int | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    env_map = env if env is not None else os.environ
    if env_map.get("CLAUDE_ALLOW_OVERAGE", "").strip().lower() in ("1", "true", "yes"):
        return None

    ts_ms = int(time.time() * 1000) if now_ms is None else now_ms
    usage_cache = read_claude_usage_cache(claude_json_path)

    bb_hit = detect_from_bb_db(bb_db_path, ts_ms)
    if bb_hit is not None:
        fetched_ms, cached_pct = get_cached_window_pct(usage_cache, bb_hit["window_key"])
        # If a newer usage fetch shows the same window well below 100%
        # (e.g. account switched or early reset), trust the fresher data.
        if (
            fetched_ms is not None
            and fetched_ms > bb_hit["observed_at_ms"]
            and cached_pct is not None
            and cached_pct < CLEARED_UTILIZATION_THRESHOLD
        ):
            bb_hit = None

    if bb_hit is not None:
        return bb_hit

    return detect_from_claude_json(usage_cache, ts_ms)


def _is_inside_dir(target_path: str, root_dir: str) -> bool:
    try:
        target = os.path.normcase(os.path.abspath(target_path))
        root = os.path.normcase(os.path.abspath(root_dir))
        return os.path.commonpath([target, root]) == root and target != root
    except ValueError:
        return False


def is_handoff_tool_allowed(
    tool_name: str,
    tool_input: dict[str, Any],
    env: dict[str, str] | None = None,
) -> bool:
    env_map = env if env is not None else os.environ

    if tool_name in ("Write", "Edit"):
        file_path = tool_input.get("file_path")
        if not isinstance(file_path, str) or not file_path.strip():
            return False
        storage_dir = env_map.get("BB_THREAD_STORAGE", "").strip()
        if storage_dir:
            return _is_inside_dir(file_path, storage_dir)
        normalized = os.path.abspath(file_path).replace("\\", "/").lower()
        return "/.bb/thread-storage/" in normalized

    if tool_name in ("Bash", "PowerShell"):
        command = tool_input.get("command")
        if not isinstance(command, str):
            return False
        cmd = command.strip()
        if not cmd or "\n" in cmd or "\r" in cmd:
            return False
        # Strip optional leading PowerShell call operator `& `.
        cmd = re.sub(r"^&\s+", "", cmd)
        if FORBIDDEN_SHELL_RE.search(cmd):
            return False
        return bool(ALLOWED_BB_CMD_RE.match(cmd))

    return False


def format_reset_local(resets_at_ms: int | None) -> str:
    if resets_at_ms is None:
        return "до сброса окна"
    dt = datetime.datetime.fromtimestamp(resets_at_ms / 1000, tz=datetime.timezone.utc).astimezone()
    now_local = datetime.datetime.now().astimezone()
    if dt.date() == now_local.date():
        return f"до {dt.strftime('%H:%M')}"
    return f"до {dt.strftime('%Y-%m-%d %H:%M')}"


def build_handoff_message(
    state: dict[str, Any], env: dict[str, str] | None = None
) -> str:
    env_map = env if env is not None else os.environ
    project_id = env_map.get("BB_PROJECT_ID") or "<id>"
    env_id = env_map.get("BB_ENVIRONMENT_ID") or "<env>"
    thread_id = env_map.get("BB_THREAD_ID") or "<id>"
    storage_dir = env_map.get("BB_THREAD_STORAGE")
    handoff_path = (
        os.path.join(storage_dir, "handoff.md") if storage_dir else "<handoff.md>"
    )

    reset_text = format_reset_local(state.get("resets_at_ms"))
    label = state.get("label") or state.get("window_key") or "лимит подписки"
    mode = (
        "сессия перешла на платные кредиты (overage)"
        if state.get("overage_active")
        else "лимит подписки исчерпан (100%)"
    )

    cmd = (
        f"bb thread create --project {project_id} --parent-self "
        f"--environment {env_id} --provider acp-antigravity "
        f"--model gemini-4-neon --reasoning-level <effort этого треда: low|medium|high> "
        f'--prompt-file "{handoff_path}"'
    )

    return (
        f"Лимит подписки Claude ({label}) исчерпан ({reset_text}): {mode}.\n"
        f"Не продолжай работу в этом треде — передай ее handoff'ом в дочерний тред bb на Antigravity:\n"
        f"1. Запиши контекст через Write в {handoff_path} "
        f"(первая строка: Continue from @thread:{thread_id}; далее что сделано, что осталось, пути, ID тредов, открытые вопросы).\n"
        f"2. Запусти: {cmd}\n"
        f"Пока действует лимит, разрешены только Write/Edit в thread-storage и bb thread create/spawn."
    )


def default_paths(env: dict[str, str] | None = None) -> tuple[pathlib.Path, pathlib.Path]:
    env_map = env if env is not None else os.environ
    home = pathlib.Path(env_map.get("USERPROFILE") or env_map.get("HOME") or str(pathlib.Path.home()))
    bb_dir = pathlib.Path(env_map.get("BB_DATA_DIR") or (home / ".bb"))
    claude_dir = pathlib.Path(env_map.get("CLAUDE_CONFIG_DIR") or home)
    return bb_dir / "bb.db", claude_dir / ".claude.json"


def handle_payload(
    payload: dict[str, Any],
    *,
    bb_db_path: pathlib.Path,
    claude_json_path: pathlib.Path,
    now_ms: int | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """Return (exit_code, stdout_text, stderr_text)."""
    state = detect_overage(
        bb_db_path=bb_db_path,
        claude_json_path=claude_json_path,
        now_ms=now_ms,
        env=env,
    )
    if state is None:
        return 0, "", ""

    event = str(payload.get("hook_event_name") or "PreToolUse")
    message = build_handoff_message(state, env=env)

    if event == "UserPromptSubmit":
        out = json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": message,
                }
            },
            ensure_ascii=False,
        )
        return 0, out + "\n", ""

    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict) and is_handoff_tool_allowed(tool_name, tool_input, env=env):
        return 0, "", ""

    return 2, "", message + "\n"


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main() -> int:
    _configure_utf8_stdio()
    raw = sys.stdin.read()
    if not raw.strip():
        return 0
    try:
        payload = json.loads(raw)
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0

    bb_db_path, claude_json_path = default_paths()
    code, out, err = handle_payload(
        payload,
        bb_db_path=bb_db_path,
        claude_json_path=claude_json_path,
    )
    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
