"""Ворота постановки в `scripts/dispatch.sh`: отказ до каталога задачи и до herdr."""

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2]
DISPATCH = PLUGIN / "scripts" / "dispatch.sh"
# Замер: отказ до herdr — 0,1 с, полный путь с двойником до первого сбоя — 0,5 с;
# узел Jenkins медленнее в 4,5 раза; предел — предохранитель от зависания.

# Двойник herdr: пишет argv строкой и отвечает пустыми списками.
FAKE_HERDR = """#!/usr/bin/env bash
printf '%s\\t' "$@" >> "$FAKE_HERDR_LOG"
printf '\\n' >> "$FAKE_HERDR_LOG"
case "$1 $2" in
    "workspace list") echo '{"result":{"workspaces":[]}}' ;;
    "agent list") cat "$FAKE_AGENTS" 2> /dev/null || echo '{"result":{"agents":[]}}' ;;
    *) echo '{"result":{}}' ;;
esac
exit 0
"""

FULL = """# Задача t

## Цель

Сделать.

## Критерий готовности

`pytest -q` — зелёный.

## Условие остановки

Падение теста — отчёт.

## Приоритеты

Развилок нет — линейная задача.

## Ссылки

- Прочитанное при постановке: `CLAUDE.md`.
- Справка: не нужна — проба.
"""


class DispatchGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(os.path.realpath(self.tmp.name))
        self.base = base
        self.root = base / "mono"
        (self.root / ".git").mkdir(parents=True)
        self.results = base / "results"
        self.results.mkdir()
        bin_dir = base / "bin"
        bin_dir.mkdir()
        for name, body in (
            ("herdr", FAKE_HERDR),
            ("claude", "#!/usr/bin/env bash\nexit 0\n"),
        ):
            tool = bin_dir / name
            tool.write_text(body, encoding="utf-8")
            tool.chmod(0o755)
        self.log = base / "herdr.log"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("DUTY_")}
        self.env.update(
            HERDR_ENV="1",
            DUTY_SIGNALS_DIR=str(base / "signals"),
            DUTY_RESULTS_DIR=str(self.results),
            DUTY_CONFIG_USER=str(base / "no-user-config.toml"),
            FAKE_HERDR_LOG=str(self.log),
            FAKE_AGENTS=str(base / "agents.json"),
            CLAUDE_CONFIG_DIR=str(base / "claude"),
            PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        )
        self.env.pop("CLAUDE_PROJECT_DIR", None)

    def dispatch(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "bash",
                str(DISPATCH),
                "gate",
                "sonnet",
                *args,
                "--root",
                str(self.root),
                "--results",
                str(self.results),
            ],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def write_brief(self, text: str) -> Path:
        path = self.base / "brief.md"
        path.write_text(text, encoding="utf-8")
        return path

    def assert_refused(self, r: subprocess.CompletedProcess[str], needle: str) -> None:
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(needle, r.stdout + r.stderr)
        self.assertFalse((self.results / "gate").exists(), "каталог задачи создан")
        self.assertFalse(self.log.exists(), "herdr вызван")

    def test_each_section_required(self) -> None:
        cases = {
            "Цель": "## Цель\n\nСделать.\n\n",
            "Критерий готовности": "## Критерий готовности\n\n`pytest -q` — зелёный.\n\n",
            "Условие остановки": "## Условие остановки\n\nПадение теста — отчёт.\n\n",
            "Приоритеты": "## Приоритеты\n\nРазвилок нет — линейная задача.\n\n",
            "Ссылки": "## Ссылки\n\n- Прочитанное при постановке: `CLAUDE.md`.\n- Справка: не нужна — проба.\n",
        }
        for name, cut in cases.items():
            with self.subTest(name=name):
                brief = self.write_brief(FULL.replace(cut, ""))
                self.assert_refused(self.dispatch("--brief", str(brief)), name)

    def test_read_subsection_required(self) -> None:
        brief = self.write_brief(
            FULL.replace(
                "- Прочитанное при постановке: `CLAUDE.md`.", "- Правила — `rules.md`."
            )
        )
        self.assert_refused(
            self.dispatch("--brief", str(brief)), "Прочитанное при постановке"
        )

    def test_dash_only_section_refused(self) -> None:
        brief = self.write_brief(FULL.replace("Падение теста — отчёт.", "—"))
        self.assert_refused(self.dispatch("--brief", str(brief)), "Условие остановки")

    def test_criterion_without_command_refused(self) -> None:
        brief = self.write_brief(FULL.replace("`pytest -q` — зелёный.", "Всё зелёное."))
        self.assert_refused(self.dispatch("--brief", str(brief)), "не названа команда")

    def test_full_brief_passes_gate(self) -> None:
        brief = self.write_brief(FULL)
        r = self.dispatch("--brief", str(brief))
        self.assertNotIn("ворота", r.stdout + r.stderr)
        self.assertNotIn("не проходит", r.stdout + r.stderr)
        self.assertTrue(
            self.log.exists(), "herdr не вызван: запуск остановлен воротами"
        )
        self.assertEqual(
            (self.results / "gate" / "brief.md").read_text(encoding="utf-8")[:12],
            "# Задача t\n\n",
        )

    def test_goal_requires_all_keys(self) -> None:
        keys = {
            "--done": "`true` зелёный",
            "--stop": "падение — отчёт",
            "--priorities": "развилок нет — линейная задача",
            "--read": "`CLAUDE.md`",
            "--recall": "не нужна — проба",
        }
        for missing in keys:
            with self.subTest(missing=missing):
                args = ["--goal", "Сделать"]
                for key, value in keys.items():
                    if key != missing:
                        args += [key, value]
                self.assert_refused(self.dispatch(*args), missing)

    def test_goal_done_without_command_refused(self) -> None:
        r = self.dispatch(
            "--goal",
            "Сделать",
            "--done",
            "всё готово",
            "--stop",
            "стоп",
            "--priorities",
            "развилок нет — линейная задача",
            "--read",
            "`CLAUDE.md`",
            "--recall",
            "не нужна — проба",
        )
        self.assert_refused(r, "не названа команда")

    def test_goal_builds_brief_with_values(self) -> None:
        r = self.dispatch(
            "--goal",
            "Цель & смысл",
            "--done",
            "`pytest -q` зелёный",
            "--stop",
            "падение — отчёт",
            "--priorities",
            "развилок нет — линейная задача",
            "--read",
            "`CLAUDE.md`",
            "--recall",
            "не нужна — решения A & B сверены",
        )
        self.assertNotIn("не проходит", r.stdout + r.stderr)
        text = (self.results / "gate" / "brief.md").read_text(encoding="utf-8")
        for value in (
            "Цель & смысл",
            "`pytest -q` зелёный",
            "падение — отчёт",
            "развилок нет — линейная задача",
            "Прочитанное при постановке: `CLAUDE.md`",
            "Справка: не нужна — решения A & B сверены",
        ):
            self.assertIn(value, text)
        self.assertNotIn("{{", text.split("## Раздел для субагентов")[0])

    def recall_file(self, age_s: float) -> Path:
        path = self.results / "recall" / "topic-20261106-1200.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("справка\n", encoding="utf-8")
        stamp = time.time() - age_s
        os.utime(path, (stamp, stamp))
        return path

    def brief_with_recall(self, line: str) -> Path:
        return self.write_brief(FULL.replace("- Справка: не нужна — проба.", line))

    def test_recall_line_required(self) -> None:
        brief = self.brief_with_recall("")
        self.assert_refused(self.dispatch("--brief", str(brief)), "Ссылки / Справка")

    def test_recall_fresh_file_passes(self) -> None:
        self.recall_file(3600)
        for value in (
            "../results/recall/topic-20261106-1200.md",
            str(self.results / "recall" / "topic-20261106-1200.md"),
        ):
            with self.subTest(value=value):
                brief = self.brief_with_recall(f"- Справка: `{value}`")
                r = self.dispatch("--brief", str(brief))
                self.assertNotIn("не проходит", r.stdout + r.stderr)
                self.assertTrue(self.log.exists(), r.stdout + r.stderr)
                self.log.unlink()
                shutil.rmtree(self.results / "gate")

    def test_recall_old_file_refused(self) -> None:
        self.recall_file(25 * 3600)
        brief = self.brief_with_recall(
            "- Справка: ../results/recall/topic-20261106-1200.md"
        )
        self.assert_refused(self.dispatch("--brief", str(brief)), "старше суток")

    def test_recall_missing_file_refused(self) -> None:
        brief = self.brief_with_recall("- Справка: ../results/recall/нет.md")
        self.assert_refused(self.dispatch("--brief", str(brief)), "файла нет")

    def test_recall_not_needed_without_reason_refused(self) -> None:
        brief = self.brief_with_recall("- Справка: не нужна")
        self.assert_refused(self.dispatch("--brief", str(brief)), "Ссылки / Справка")

    def test_recall_not_a_recall_file_refused(self) -> None:
        (self.root / "todo.local.md").write_text("x\n", encoding="utf-8")
        brief = self.brief_with_recall("- Справка: todo.local.md")
        self.assert_refused(
            self.dispatch("--brief", str(brief)), "не итог /duty:recall"
        )

    def test_goal_recall_path_written_to_brief(self) -> None:
        self.recall_file(60)
        r = self.dispatch(
            "--goal",
            "Сделать",
            "--done",
            "`true` зелёный",
            "--stop",
            "стоп",
            "--priorities",
            "развилок нет — линейная задача",
            "--read",
            "`CLAUDE.md`",
            "--recall",
            "../results/recall/topic-20261106-1200.md",
        )
        self.assertNotIn("не проходит", r.stdout + r.stderr)
        text = (self.results / "gate" / "brief.md").read_text(encoding="utf-8")
        self.assertIn("- Справка: ../results/recall/topic-20261106-1200.md", text)

    def test_goal_recall_old_file_refused(self) -> None:
        self.recall_file(25 * 3600)
        r = self.dispatch(
            "--goal",
            "Сделать",
            "--done",
            "`true` зелёный",
            "--stop",
            "стоп",
            "--priorities",
            "развилок нет — линейная задача",
            "--read",
            "`CLAUDE.md`",
            "--recall",
            "../results/recall/topic-20261106-1200.md",
        )
        self.assert_refused(r, "старше суток")

    def test_done_without_goal_is_usage_error(self) -> None:
        brief = self.write_brief(FULL)
        self.assert_refused(
            self.dispatch("--brief", str(brief), "--done", "`x`"), "--goal"
        )

    def test_no_brief_goal_or_resume_refused(self) -> None:
        self.assert_refused(self.dispatch(), "--brief")

    def test_resume_does_not_check_brief(self) -> None:
        task = self.results / "gate"
        task.mkdir()
        (task / "brief.md").write_text("# Задача\n\nбез разделов\n", encoding="utf-8")
        (task / "state.md").write_text("Шаг: 2\n", encoding="utf-8")
        r = self.dispatch("--resume")
        self.assertNotIn("не проходит", r.stdout + r.stderr)
        self.assertNotIn("нужна записка", r.stdout + r.stderr)
        self.assertTrue(
            self.log.exists(), "herdr не вызван: --resume остановлен воротами"
        )

    def goal_dispatch(self) -> subprocess.CompletedProcess[str]:
        return self.dispatch(
            "--goal",
            "Сделать",
            "--done",
            "`true` зелёный",
            "--stop",
            "падение — отчёт",
            "--priorities",
            "развилок нет — линейная задача",
            "--read",
            "`CLAUDE.md`",
            "--recall",
            "не нужна — проба",
        )

    def registry(self, name_json: str) -> None:
        reg = self.base / "claude" / "sessions"
        reg.mkdir(parents=True, exist_ok=True)
        (reg / f"{os.getpid()}.json").write_text(name_json, encoding="utf-8")

    def session_name_function(self) -> str:
        """Вызов claude_session_name из сценария: двойник herdr не доходит до записки."""
        text = DISPATCH.read_text(encoding="utf-8")
        start = text.index("claude_session_name() {")
        end = text.index("\n}\n", start) + 3
        r = subprocess.run(
            ["bash", "-c", text[start:end] + "\nclaude_session_name"],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        return r.stdout.strip() if r.returncode == 0 else ""

    def test_terminal_title_is_not_session_name(self) -> None:
        # Агент панели без имени, с автоматическим заголовком разговора.
        (self.base / "agents.json").write_text(
            '{"result":{"agents":[{"pane_id":"p1","name":null,'
            '"terminal_title_stripped":"Пароль роли и вопросы"}]}}',
            encoding="utf-8",
        )
        self.env["HERDR_PANE_ID"] = "p1"
        r = self.goal_dispatch()
        self.assertIn("имя главной сессии не определено", r.stderr)
        self.assertIn("--main", r.stderr)
        self.assertNotIn("Пароль роли", r.stdout + r.stderr)

    def test_session_name_from_ancestor_registry(self) -> None:
        # Предок теста (процесс Python) записан в реестре сессий; имя с пробелом.
        self.registry('{"pid": 1, "name": "main ee"}')
        self.assertEqual(self.session_name_function(), "main ee")
        r = self.goal_dispatch()
        self.assertNotIn("имя главной сессии не определено", r.stderr)

    def test_registry_without_name_is_undefined(self) -> None:
        self.registry('{"pid": 1}')
        self.assertEqual(self.session_name_function(), "")

    def test_main_key_skips_registry(self) -> None:
        r = self.dispatch(
            "--goal",
            "Сделать",
            "--done",
            "`true` зелёный",
            "--stop",
            "стоп",
            "--priorities",
            "развилок нет — линейная задача",
            "--read",
            "`CLAUDE.md`",
            "--recall",
            "не нужна — проба",
            "--main",
            "явное",
        )
        self.assertNotIn("имя главной сессии не определено", r.stderr)

    # Ворота приёмки и команды pending, accept.

    def finished_task(self, name: str, ledger: bool = False) -> Path:
        task = self.results / name
        task.mkdir()
        (task / "brief.md").write_text(
            f"# Задача {name}\n\n## Служебное\n\n- workspace: `w9`, метка\n",
            encoding="utf-8",
        )
        (task / "state.md").write_text("Шаг: завершено\n", encoding="utf-8")
        (task / "report.md").write_text("# Итог\n", encoding="utf-8")
        if ledger:
            (task / "created.jsonl").write_text("", encoding="utf-8")
        return task

    def run_dispatch(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "bash",
                str(DISPATCH),
                *args,
                "--root",
                str(self.root),
                "--results",
                str(self.results),
            ],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_unaccepted_task_refuses_start(self) -> None:
        self.finished_task("old")
        r = self.dispatch("--brief", str(self.write_brief(FULL)))
        self.assert_refused(r, "без приёмки")
        self.assertIn("| old | ждёт приёмки |", r.stderr)
        self.assertIn("accept <имя>", r.stderr)
        self.assertIn("hold.md", r.stderr)

    def test_held_task_does_not_refuse_start(self) -> None:
        old = self.finished_task("old")
        (old / "hold.md").write_text(
            "причина: ждёт набора\nусловие: signal never-given\n", encoding="utf-8"
        )
        r = self.dispatch("--brief", str(self.write_brief(FULL)))
        self.assertNotIn("без приёмки", r.stderr)
        self.assertTrue(self.log.exists(), r.stdout + r.stderr)

    def test_resume_ignores_unaccepted(self) -> None:
        self.finished_task("old")
        task = self.results / "gate"
        task.mkdir()
        (task / "brief.md").write_text("# Задача\n", encoding="utf-8")
        (task / "state.md").write_text("Шаг: 2\n", encoding="utf-8")
        r = self.dispatch("--resume")
        self.assertNotIn("без приёмки", r.stderr)
        self.assertTrue(self.log.exists(), r.stdout + r.stderr)
        self.assertFalse((task / "created.jsonl").exists())

    def test_new_task_gets_empty_ledger(self) -> None:
        self.dispatch("--brief", str(self.write_brief(FULL)))
        ledger = self.results / "gate" / "created.jsonl"
        self.assertTrue(ledger.is_file())
        self.assertEqual(ledger.read_text(encoding="utf-8"), "")

    def test_pending_exit_code(self) -> None:
        r = self.run_dispatch("pending")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.finished_task("old")
        r = self.run_dispatch("pending")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("| old | ждёт приёмки | по содержимому |", r.stdout)
        self.assertFalse(self.log.exists(), "pending вызвал herdr")

    def test_accept_without_ledger_needs_apply(self) -> None:
        old = self.finished_task("old")
        r = self.run_dispatch("accept", "old")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("dry_run=old", r.stdout)
        self.assertTrue(old.is_dir())
        r = self.run_dispatch("accept", "old", "apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("accepted=old", r.stdout)
        self.assertFalse(old.exists())

    def test_accept_with_ledger_acts_at_once(self) -> None:
        task = self.finished_task("new", ledger=True)
        r = self.run_dispatch("accept", "new")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"report={task / 'report.md'}", r.stdout)
        self.assertIn("accepted=new", r.stdout)
        self.assertFalse(task.exists())
        self.assertEqual(self.run_dispatch("pending").returncode, 0)

    def test_accept_refuses_running_task(self) -> None:
        task = self.finished_task("run", ledger=True)
        (task / "state.md").write_text("Шаг: 3\n", encoding="utf-8")
        r = self.run_dispatch("accept", "run")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("refused=run", r.stdout)
        self.assertTrue(task.is_dir())


if __name__ == "__main__":
    unittest.main()
