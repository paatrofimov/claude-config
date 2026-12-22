import datetime
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import check_claude_overage as hook  # noqa: E402


def make_bb_db(path: pathlib.Path, events: list[tuple[str, str, int, dict]]) -> None:
    """Create a minimal bb.db with threads and events tables."""
    con = sqlite3.connect(str(path))
    cur = con.cursor()
    cur.execute(
        """
        CREATE TABLE threads (
            id TEXT PRIMARY KEY,
            provider_id TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE events (
            id TEXT PRIMARY KEY,
            thread_id TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            type TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            data TEXT NOT NULL
        )
        """
    )
    seen_threads: dict[str, int] = {}
    for idx, (thread_id, ev_type, created_at, data) in enumerate(events, 1):
        seen_threads[thread_id] = max(seen_threads.get(thread_id, 0), created_at)
        cur.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
            (f"evt_{idx}", thread_id, idx, ev_type, created_at, json.dumps(data)),
        )
    for thread_id, updated_at in seen_threads.items():
        cur.execute(
            "INSERT INTO threads VALUES (?, ?, ?)",
            (thread_id, "claude-code", updated_at),
        )
    con.commit()
    con.close()


def make_rate_limit_event(
    *,
    window_key: str = "five_hour",
    window_status: str = "blocked",
    resets_at_ms: int | None,
    overage_status: str | None = "allowed",
    provider_id: str = "claude-code",
) -> dict:
    return {
        "providerThreadId": "session-1",
        "rateLimits": {
            "providerId": provider_id,
            "status": "allowed" if overage_status == "allowed" else window_status,
            "kind": "subscription-window",
            "windows": [
                {
                    "providerKey": window_key,
                    "label": "Five-hour limit" if window_key == "five_hour" else window_key,
                    "status": window_status,
                    "resetsAtMs": resets_at_ms,
                }
            ],
            "reachedReason": window_key if window_status == "blocked" else None,
            "overageStatus": overage_status,
            "overageReason": None,
        },
    }


def make_claude_json(
    path: pathlib.Path,
    *,
    fetched_at_ms: int,
    five_hour_pct: float = 0,
    five_hour_resets_iso: str | None = None,
    seven_day_pct: float = 0,
    seven_day_resets_iso: str | None = None,
    extra_enabled: bool = True,
) -> None:
    payload = {
        "cachedUsageUtilization": {
            "fetchedAtMs": fetched_at_ms,
            "utilization": {
                "five_hour": {
                    "utilization": int(five_hour_pct),
                    "utilization_precise": five_hour_pct,
                    "resets_at": five_hour_resets_iso,
                },
                "seven_day": {
                    "utilization": int(seven_day_pct),
                    "utilization_precise": seven_day_pct,
                    "resets_at": seven_day_resets_iso,
                },
                "extra_usage": {
                    "is_enabled": extra_enabled,
                },
            },
        }
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


class TestCheckClaudeOverage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.db_path = self.root / "bb.db"
        self.claude_json = self.root / ".claude.json"
        self.storage = self.root / "thread-storage" / "thr_test123"
        self.storage.mkdir(parents=True)
        self.now_ms = 1_800_000_000_000  # fixed timestamp in ms
        self.env = {
            "BB_PROJECT_ID": "proj_demo",
            "BB_ENVIRONMENT_ID": "env_demo",
            "BB_THREAD_ID": "thr_test123",
            "BB_THREAD_STORAGE": str(self.storage),
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_blocks_regular_tools_on_bb_db_overage(self) -> None:
        make_bb_db(
            self.db_path,
            [
                (
                    "thr_other",
                    "provider/rateLimits/updated",
                    self.now_ms - 60_000,
                    make_rate_limit_event(resets_at_ms=self.now_ms + 900_000),
                )
            ],
        )

        for tool_name, tool_input in [
            ("Read", {"file_path": str(self.root / "app.cs")}),
            ("Edit", {"file_path": str(self.root / "app.cs")}),
            ("Write", {"file_path": str(self.root / "app.cs")}),
            ("Write", {"file_path": str(self.storage / ".." / "escape.md")}),
            ("Grep", {"pattern": "foo"}),
            ("Bash", {"command": "git status"}),
            ("PowerShell", {"command": "dotnet test"}),
            ("PowerShell", {"command": "git status; bb thread create --parent-self --prompt hi"}),
            ("Bash", {"command": "bb thread create --parent-self --prompt-file a.md && git push"}),
            ("Bash", {"command": 'bb thread create --prompt "$(whoami)"'}),
            ("PowerShell", {"command": "bb thread delete thr_123"}),
        ]:
            with self.subTest(tool=tool_name, input=tool_input):
                code, out, err = hook.handle_payload(
                    {
                        "hook_event_name": "PreToolUse",
                        "tool_name": tool_name,
                        "tool_input": tool_input,
                    },
                    bb_db_path=self.db_path,
                    claude_json_path=self.claude_json,
                    now_ms=self.now_ms,
                    env=self.env,
                )
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn("bb thread create --project proj_demo --parent-self --environment env_demo", err)
                self.assertIn("--provider acp-antigravity --model gemini-4-neon --reasoning-level <effort этого треда", err)
                self.assertIn("Continue from @thread:thr_test123", err)

    def test_allows_handoff_tools_on_bb_db_overage(self) -> None:
        make_bb_db(
            self.db_path,
            [
                (
                    "thr_test123",
                    "provider/rateLimits/updated",
                    self.now_ms - 10_000,
                    make_rate_limit_event(resets_at_ms=self.now_ms + 900_000),
                )
            ],
        )
        handoff_file = str(self.storage / "handoff.md")
        for tool_name, tool_input in [
            ("Write", {"file_path": handoff_file, "content": "Continue from @thread:thr_test123"}),
            ("Edit", {"file_path": handoff_file, "old_string": "a", "new_string": "b"}),
            (
                "PowerShell",
                {
                    "command": (
                        f'bb thread create --project proj_demo --parent-self --environment env_demo '
                        f'--provider acp-antigravity --model gemini-4-neon --reasoning-level medium '
                        f'--prompt-file "{handoff_file}"'
                    )
                },
            ),
            ("Bash", {"command": f'bb thread spawn --parent-self --prompt-file "{handoff_file}"'}),
            ("PowerShell", {"command": f'& "$env:BB_CLI" thread create --parent-self --prompt-file "{handoff_file}"'}),
            ("Bash", {"command": "bb status"}),
        ]:
            with self.subTest(tool=tool_name, input=tool_input):
                code, out, err = hook.handle_payload(
                    {
                        "hook_event_name": "PreToolUse",
                        "tool_name": tool_name,
                        "tool_input": tool_input,
                    },
                    bb_db_path=self.db_path,
                    claude_json_path=self.claude_json,
                    now_ms=self.now_ms,
                    env=self.env,
                )
                self.assertEqual(code, 0)
                self.assertEqual(out, "")
                self.assertEqual(err, "")

    def test_user_prompt_submit_injects_context_without_blocking(self) -> None:
        make_bb_db(
            self.db_path,
            [
                (
                    "thr_test123",
                    "provider/rateLimits/updated",
                    self.now_ms - 5_000,
                    make_rate_limit_event(resets_at_ms=self.now_ms + 600_000),
                )
            ],
        )
        code, out, err = hook.handle_payload(
            {"hook_event_name": "UserPromptSubmit", "prompt": "продолжи задачу"},
            bb_db_path=self.db_path,
            claude_json_path=self.claude_json,
            now_ms=self.now_ms,
            env=self.env,
        )
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        parsed = json.loads(out)
        self.assertEqual(parsed["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn("Continue from @thread:thr_test123", parsed["hookSpecificOutput"]["additionalContext"])

    def test_allows_after_reset_time(self) -> None:
        make_bb_db(
            self.db_path,
            [
                (
                    "thr_test123",
                    "provider/rateLimits/updated",
                    self.now_ms - 3_600_000,
                    make_rate_limit_event(resets_at_ms=self.now_ms - 1_000),
                )
            ],
        )
        code, _, err = hook.handle_payload(
            {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "git status"}},
            bb_db_path=self.db_path,
            claude_json_path=self.claude_json,
            now_ms=self.now_ms,
            env=self.env,
        )
        self.assertEqual(code, 0)
        self.assertEqual(err, "")

    def test_allows_when_newer_bb_event_is_allowed(self) -> None:
        make_bb_db(
            self.db_path,
            [
                (
                    "thr_test123",
                    "provider/rateLimits/updated",
                    self.now_ms - 120_000,
                    make_rate_limit_event(window_status="blocked", resets_at_ms=self.now_ms + 600_000),
                ),
                (
                    "thr_test123",
                    "provider/rateLimits/updated",
                    self.now_ms - 10_000,
                    make_rate_limit_event(window_status="allowed", resets_at_ms=self.now_ms + 600_000, overage_status=None),
                ),
            ],
        )
        code, _, _ = hook.handle_payload(
            {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": "a.txt"}},
            bb_db_path=self.db_path,
            claude_json_path=self.claude_json,
            now_ms=self.now_ms,
            env=self.env,
        )
        self.assertEqual(code, 0)

    def test_newer_claude_json_below_threshold_clears_stale_bb_event(self) -> None:
        make_bb_db(
            self.db_path,
            [
                (
                    "thr_test123",
                    "provider/rateLimits/updated",
                    self.now_ms - 120_000,
                    make_rate_limit_event(resets_at_ms=self.now_ms + 600_000),
                )
            ],
        )
        make_claude_json(
            self.claude_json,
            fetched_at_ms=self.now_ms - 10_000,
            five_hour_pct=5,
            five_hour_resets_iso=None,
        )
        code, _, _ = hook.handle_payload(
            {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": "a.txt"}},
            bb_db_path=self.db_path,
            claude_json_path=self.claude_json,
            now_ms=self.now_ms,
            env=self.env,
        )
        self.assertEqual(code, 0)

    def test_claude_json_fallback_blocks_at_100_and_allows_below(self) -> None:
        future_iso = datetime.datetime.fromtimestamp(
            (self.now_ms + 900_000) / 1000, tz=datetime.timezone.utc
        ).isoformat()
        make_claude_json(
            self.claude_json,
            fetched_at_ms=self.now_ms - 30_000,
            five_hour_pct=100,
            five_hour_resets_iso=future_iso,
            extra_enabled=True,
        )
        code, _, err = hook.handle_payload(
            {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "pytest"}},
            bb_db_path=self.db_path,  # does not exist
            claude_json_path=self.claude_json,
            now_ms=self.now_ms,
            env=self.env,
        )
        self.assertEqual(code, 2)
        self.assertIn("overage", err)

        make_claude_json(
            self.claude_json,
            fetched_at_ms=self.now_ms - 10_000,
            five_hour_pct=99.5,
            five_hour_resets_iso=future_iso,
            extra_enabled=True,
        )
        code2, _, _ = hook.handle_payload(
            {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "pytest"}},
            bb_db_path=self.db_path,
            claude_json_path=self.claude_json,
            now_ms=self.now_ms,
            env=self.env,
        )
        self.assertEqual(code2, 0)

    def test_escape_hatch_allows_everything(self) -> None:
        make_bb_db(
            self.db_path,
            [
                (
                    "thr_test123",
                    "provider/rateLimits/updated",
                    self.now_ms - 10_000,
                    make_rate_limit_event(resets_at_ms=self.now_ms + 900_000),
                )
            ],
        )
        env = dict(self.env, CLAUDE_ALLOW_OVERAGE="1")
        code, _, _ = hook.handle_payload(
            {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "git status"}},
            bb_db_path=self.db_path,
            claude_json_path=self.claude_json,
            now_ms=self.now_ms,
            env=env,
        )
        self.assertEqual(code, 0)

    def test_subprocess_cli_end_to_end(self) -> None:
        now_ms = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)
        make_bb_db(
            self.db_path,
            [
                (
                    "thr_test123",
                    "provider/rateLimits/updated",
                    now_ms - 5_000,
                    make_rate_limit_event(resets_at_ms=now_ms + 900_000),
                )
            ],
        )
        script = pathlib.Path(__file__).resolve().parent / "check_claude_overage.py"
        env = dict(
            os.environ,
            BB_DATA_DIR=str(self.root),
            CLAUDE_CONFIG_DIR=str(self.root),
            **self.env,
        )
        env.pop("CLAUDE_ALLOW_OVERAGE", None)

        # Blocked tool -> exit 2
        blocked = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(
                {
                    "hook_event_name": "PreToolUse",
                    "tool_name": "PowerShell",
                    "tool_input": {"command": "git status"},
                }
            ),
            text=True,
            encoding="utf-8",
            capture_output=True,
            env=env,
        )
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("Continue from @thread:thr_test123", blocked.stderr)

        # Allowed handoff Write -> exit 0
        allowed = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(
                {
                    "hook_event_name": "PreToolUse",
                    "tool_name": "Write",
                    "tool_input": {
                        "file_path": str(self.storage / "handoff.md"),
                        "content": "Continue from @thread:thr_test123",
                    },
                }
            ),
            text=True,
            encoding="utf-8",
            capture_output=True,
            env=env,
        )
        self.assertEqual(allowed.returncode, 0)
        self.assertEqual(allowed.stderr, "")


if __name__ == "__main__":
    unittest.main()
