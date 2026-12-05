"""Хук `hooks/session-start.sh`: перечень задач, ждущих приёмки (двойник dispatch.sh)."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2]
HOOK = PLUGIN / "hooks" / "session-start.sh"

# Двойник dispatch.sh: list и stalled — пустая таблица, pending — по файлу.
FAKE_DISPATCH = """#!/usr/bin/env bash
case "$1" in
    list | stalled) printf 'a | b\\n---|---\\n' ;;
    pending)
        cat "$FAKE_PENDING"
        exit "$(cat "$FAKE_PENDING_RC")"
        ;;
esac
"""


@unittest.skipUnless(shutil.which("jq"), "нужен jq")
class SessionStartPendingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(os.path.realpath(self.tmp.name))
        scripts = self.base / "plugin" / "scripts"
        scripts.mkdir(parents=True)
        fake = scripts / "dispatch.sh"
        fake.write_text(FAKE_DISPATCH)
        fake.chmod(0o755)
        (self.base / "proj").mkdir()
        self.pending = self.base / "pending.txt"
        self.rc = self.base / "pending.rc"

    def run_hook(self, table: str, rc: int) -> str:
        self.pending.write_text(table)
        self.rc.write_text(str(rc))
        env = {
            **os.environ,
            "HERDR_ENV": "1",
            "CLAUDE_PLUGIN_ROOT": str(self.base / "plugin"),
            "CLAUDE_PROJECT_DIR": str(self.base / "proj"),
            "FAKE_PENDING": str(self.pending),
            "FAKE_PENDING_RC": str(self.rc),
        }
        env.pop("DUTY_ROLE", None)
        r = subprocess.run(
            ["bash", str(HOOK)],
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_waiting_tasks_listed_with_hint(self) -> None:
        rows = "".join(
            f"| t{i} | ждёт приёмки | created.jsonl | — |\n" for i in range(15)
        )
        text = self.run_hook("| задача | состояние |\n|---|---|\n" + rows, 1)
        self.assertIn("Задачи, ждущие приёмки (dispatch.sh pending):", text)
        self.assertIn("| t9 |", text)
        self.assertNotIn("| t10 |", text)  # шапка и разделитель + 10 строк = 12
        self.assertIn("scripts/dispatch.sh accept <имя>", text)
        self.assertIn("accept <имя> apply", text)
        self.assertIn("hold.md", text)
        self.assertIn("Запуск новых задач закрыт", text)

    def test_nothing_waiting_is_silent(self) -> None:
        text = self.run_hook(
            "| задача | состояние |\n|---|---|\n| t | задержана | x | y |\n", 0
        )
        self.assertNotIn("ждущие приёмки", text)


if __name__ == "__main__":
    unittest.main()
