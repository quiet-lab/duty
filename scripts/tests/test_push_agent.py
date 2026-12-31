"""Проверки push-agent.sh: повтор после отказа до записи байта и запрет повтора
при неоднозначном исходе.

Запуск: `python3 -I scripts/tests/test_push_agent.py` или через pytest.

Двойник herdr — свой в тесте: журнал argv (поля через табуляцию) и управляемые
отказы файлами в $FAKE_DIR:
  get_missing      — agent get отвечает agent_not_found;
  fail_once        — первый agent prompt отвечает ошибкой с этим кодом
                     (отметка fail_once.used), дальше успех;
  fail_always      — каждый agent prompt отвечает ошибкой с этим кодом;
  wait_fail        — agent wait завершается ошибкой.
Все ожидания теста — событийные (конец процесса push-agent.sh, файлы журнала);
зависание ловит внешний предел TIMEOUT_S на каждый вызов.
"""

import os
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
PUSH = SCRIPTS / "push-agent.sh"
TIMEOUT_S = 30
MAX_ATTEMPTS = 8

BRIEF = """# Задача probe

## Служебное (заполняет dispatch.sh)

- панель агента: `w9:p1`
- агент herdr и сессия Claude: `probe`, модель `opus`
"""

FAKE_HERDR = r"""#!/usr/bin/env bash
printf '%s\t' "$@" >> "$FAKE_DIR/herdr.log"
printf '\n' >> "$FAKE_DIR/herdr.log"
case "$1 $2" in
    "agent get")
        if [ -e "$FAKE_DIR/get_missing" ]; then
            echo '{"error":{"code":"agent_not_found","message":"no agent"}}'
            exit 1
        fi
        ;;
    "agent prompt")
        code=
        if [ -s "$FAKE_DIR/fail_always" ]; then
            code=$(cat "$FAKE_DIR/fail_always")
        fi
        if [ -s "$FAKE_DIR/fail_once" ] && [ ! -e "$FAKE_DIR/fail_once.used" ]; then
            : > "$FAKE_DIR/fail_once.used"
            code=$(cat "$FAKE_DIR/fail_once")
        fi
        if [ -n "$code" ]; then
            printf '{"error":{"code":"%s","message":"m"}}\n' "$code"
            exit 1
        fi
        ;;
    "agent wait")
        if [ -e "$FAKE_DIR/wait_fail" ]; then
            echo '{"error":{"code":"agent_wait_failed","message":"m"}}'
            exit 1
        fi
        ;;
esac
exit 0
"""


class PushAgentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(os.path.realpath(self.tmp.name))
        self.task = root / "task"
        self.task.mkdir()
        (self.task / "brief.md").write_text(BRIEF, encoding="utf-8")
        self.fake = root / "fake"
        self.fake.mkdir()
        bin_dir = root / "bin"
        bin_dir.mkdir()
        herdr = bin_dir / "herdr"
        herdr.write_text(FAKE_HERDR, encoding="utf-8")
        herdr.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("DUTY_")}
        self.env.update(
            FAKE_DIR=str(self.fake),
            PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        )

    def fail_always(self, code: str) -> None:
        (self.fake / "fail_always").write_text(code + "\n", encoding="utf-8")

    def fail_once(self, code: str) -> None:
        (self.fake / "fail_once").write_text(code + "\n", encoding="utf-8")

    def run_push(self, *argv: str) -> subprocess.CompletedProcess:
        """push-agent.sh до конца процесса; внешний предел — TIMEOUT_S."""
        p = subprocess.Popen(
            ["bash", str(PUSH), *argv],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            out, err = p.communicate(timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.communicate()
            self.fail(f"push-agent.sh не завершился за {TIMEOUT_S} с")
        return subprocess.CompletedProcess(p.args, p.returncode, out, err)

    def calls(self, *prefix: str) -> list[list[str]]:
        log = self.fake / "herdr.log"
        if not log.exists():
            return []
        rows = [ln.rstrip("\t").split("\t") for ln in log.read_text().splitlines()]
        return [r for r in rows if r[: len(prefix)] == list(prefix)]

    def prompts(self) -> list[list[str]]:
        return self.calls("agent", "prompt")

    def waits(self) -> list[list[str]]:
        return self.calls("agent", "wait")

    # --- повтор после отказа до записи байта ---

    def test_blocked_waits_and_retries(self) -> None:
        self.fail_once("agent_blocked")
        r = self.run_push(str(self.task), "строка")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("отправлено", r.stdout)
        prompts = self.prompts()
        self.assertEqual(len(prompts), 2)
        self.assertEqual(prompts[0][2:], ["probe", "строка"])
        self.assertEqual(prompts[1][2:], ["probe", "строка"])
        (wait,) = self.waits()
        self.assertEqual(wait[2:], ["probe", "--until", "idle", "--until", "working", "--until", "done"])

    def test_guard_active_waits_and_retries(self) -> None:
        """input_guard_active — отказ до записи байта: то же поведение, что у
        agent_blocked (ожидание снятия, повтор, код 0)."""
        self.fail_once("input_guard_active")
        r = self.run_push(str(self.task), "строка")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("отправлено", r.stdout)
        self.assertEqual(len(self.prompts()), 2)
        self.assertEqual(len(self.waits()), 1)

    def test_guard_active_no_wait_gives_up(self) -> None:
        self.fail_once("input_guard_active")
        r = self.run_push(str(self.task), "строка", "--no-wait")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.prompts()), 1)
        self.assertEqual(self.waits(), [])
        self.assertIn("не отправлена", r.stdout)

    def test_blocked_no_wait_gives_up(self) -> None:
        self.fail_once("agent_blocked")
        r = self.run_push(str(self.task), "строка", "--no-wait")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.prompts()), 1)
        self.assertEqual(self.waits(), [])

    def test_guard_active_always_gives_up_at_limit(self) -> None:
        self.fail_always("input_guard_active")
        r = self.run_push(str(self.task), "строка")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.prompts()), MAX_ATTEMPTS)
        self.assertEqual(len(self.waits()), MAX_ATTEMPTS)
        self.assertIn("недоступен", r.stdout)
        self.assertIn("не отправлена", r.stdout)

    def test_blocked_always_gives_up_at_limit(self) -> None:
        self.fail_always("agent_blocked")
        r = self.run_push(str(self.task), "строка")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.prompts()), MAX_ATTEMPTS)
        self.assertIn("всё время на диалоге", r.stdout)

    def test_wait_failure_gives_up(self) -> None:
        self.fail_once("input_guard_active")
        (self.fake / "wait_fail").touch()
        r = self.run_push(str(self.task), "строка")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.prompts()), 1)
        self.assertEqual(len(self.waits()), 1)
        self.assertIn("оборвалось", r.stdout)

    # --- неоднозначный исход: повтора нет ---

    def test_guard_cancelled_inflight_never_retries(self) -> None:
        """Посылка отменена на середине: ни ожидания, ни повтора (код 3)."""
        self.fail_always("input_guard_cancelled_inflight")
        r = self.run_push(str(self.task), "строка")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.prompts()), 1)
        self.assertEqual(self.waits(), [])
        self.assertIn("input_guard_cancelled_inflight", r.stdout)
        self.assertIn("повтора нет", r.stdout)

    def test_guard_cancelled_inflight_no_wait_flag(self) -> None:
        self.fail_always("input_guard_cancelled_inflight")
        r = self.run_push(str(self.task), "строка", "--no-wait")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.prompts()), 1)
        self.assertEqual(self.waits(), [])

    def test_prompt_lost_never_retries(self) -> None:
        self.fail_always("agent_prompt_lost")
        r = self.run_push(str(self.task), "строка")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.prompts()), 1)
        self.assertEqual(self.waits(), [])
        self.assertIn("agent_prompt_lost", r.stdout)

    def test_prompt_failed_never_retries(self) -> None:
        self.fail_always("agent_prompt_failed")
        r = self.run_push(str(self.task), "строка")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.prompts()), 1)
        self.assertEqual(self.waits(), [])
        self.assertIn("agent_prompt_failed", r.stdout)

    def test_unknown_error_never_retries(self) -> None:
        self.fail_always("agent_not_found")
        r = self.run_push(str(self.task), "строка")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.prompts()), 1)
        self.assertEqual(self.waits(), [])

    # --- прежнее поведение ---

    def test_success_first_attempt(self) -> None:
        r = self.run_push(str(self.task), "строка")
        self.assertEqual(r.returncode, 0, r.stderr)
        (prompt,) = self.prompts()
        self.assertEqual(prompt[2:], ["probe", "строка"])
        self.assertEqual(self.waits(), [])
        self.assertIn("отправлено", r.stdout)

    def test_without_service_block_no_send(self) -> None:
        (self.task / "brief.md").write_text("# Задача\n", encoding="utf-8")
        r = self.run_push(str(self.task), "строка")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.prompts(), [])
        self.assertEqual(self.calls("agent", "get"), [])

    def test_agent_not_found_no_send(self) -> None:
        (self.fake / "get_missing").touch()
        r = self.run_push(str(self.task), "строка")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual([c[2] for c in self.calls("agent", "get")], ["probe", "w9:p1"])
        self.assertEqual(self.prompts(), [])

    def test_newlines_become_spaces_and_last_block_wins(self) -> None:
        with (self.task / "brief.md").open("a", encoding="utf-8") as brief:
            brief.write(
                "\n## Служебное (после --resume)\n\n"
                "- панель агента: `w9:p7`\n"
                "- агент herdr и сессия Claude: `renamed`, модель `opus`\n"
            )
        r = self.run_push(str(self.task), "строка\nвторая")
        self.assertEqual(r.returncode, 0, r.stderr)
        (prompt,) = self.prompts()
        self.assertEqual(prompt[2:], ["renamed", "строка вторая"])

    def test_case_order_cancelled_before_active(self) -> None:
        """Порядок ветвей case: неоднозначный исход проверяется раньше
        отказа до записи байта (и в скрипте нет общего шаблона input_guard_*)."""
        src = PUSH.read_text(encoding="utf-8")
        self.assertNotIn("input_guard_*", src)
        self.assertLess(
            src.index("*input_guard_cancelled_inflight*)"),
            src.index("*input_guard_active*)"),
        )

    def test_call_error(self) -> None:
        r = self.run_push(str(self.task))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("вызов", r.stderr)
        self.assertEqual(self.prompts(), [])


if __name__ == "__main__":
    unittest.main()
