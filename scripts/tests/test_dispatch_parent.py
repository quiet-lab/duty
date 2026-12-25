"""Передача родителя при запуске dispatch.sh: сценарии способности task-dispatch.

Фальшивые тесты оснастки — только двойник herdr и наблюдаемые вызовы, файлы,
коды и вывод; настоящий herdr не используется. Каждый тест проверяет один
сценарий спецификации через штатный запуск dispatch.sh.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2]
DISPATCH = PLUGIN / "scripts" / "dispatch.sh"
SYMBOLS_FILE = PLUGIN / "scripts" / "symbols.txt"

# Двойник herdr с поддержкой --parent и workspace get.
# Управляется переменными окружения:
#   FAKE_HERDR_PARENT_MODE: accept (0), no_parent_flag (exit 2), parent_nested,
#     workspace_not_found, unknown_error
#   FAKE_HERDR_GET_PARENT: значение .result.workspace.parent_workspace_id в
#     workspace get (пустая строка — поле отсутствует)
FAKE_HERDR = r"""#!/usr/bin/env bash
printf '%s\t' "$@" >> "$FAKE_DIR/herdr.log"
printf '\n' >> "$FAKE_DIR/herdr.log"
case "$1 $2" in
    "--version "*) echo "herdr 0.9.5 ${FAKE_HERDR_BUILD-(duty-v0.9.5.1 4a69c66)}" ;;
    "workspace create")
        parent_mode="${FAKE_HERDR_PARENT_MODE:-accept}"
        case " $* " in *" --parent "*)
            case "$parent_mode" in
                accept) ;;
                no_parent_flag)
                    echo "error: unexpected argument '--parent' found" >&2
                    exit 2 ;;
                parent_nested)
                    echo '{"error":{"code":"workspace_parent_nested","message":"вложенность один уровень"}}'
                    exit 1 ;;
                workspace_not_found)
                    echo '{"error":{"code":"workspace_not_found","message":"workspace не найден"}}'
                    exit 1 ;;
                unknown_error)
                    echo '{"error":{"code":"internal_error","message":"что-то сломалось"}}'
                    exit 1 ;;
            esac ;;
        esac
        while [ $# -gt 0 ]; do [ "$1" = --label ] && label=$2; shift; done
        rm -f "$FAKE_DIR/agent_gone"
        id=w$((9 + $(jq '.result.workspaces | length' "$FAKE_DIR/ws.json")))
        jq --arg l "$label" --arg i "$id" '.result.workspaces += [{workspace_id: $i, label: $l}]' "$FAKE_DIR/ws.json" > "$FAKE_DIR/ws.tmp"
        mv "$FAKE_DIR/ws.tmp" "$FAKE_DIR/ws.json"
        echo '{"result":{"workspace":{"workspace_id":"'"$id"'"},"root_pane":{"pane_id":"p9"}}}' ;;
    "workspace get")
        if [ -r "$FAKE_DIR/get.json" ]; then
            cat "$FAKE_DIR/get.json"
        else
            echo '{"result":{"workspace":{"workspace_id":"'$3'"}}}'
        fi ;;
    "agent get")
        if [ -e "$FAKE_DIR/agent_gone" ]; then
            exit 1
        elif [ "$3" = p9 ]; then
            echo '{"result":{"agent":{"agent":"claude","agent_status":"working","tab_id":"t1"}}}'
        else
            exit 1
        fi ;;
    "workspace report-metadata")
        if [ -n "${FAKE_HERDR_NO_COLOR:-}" ]; then
            echo "error: unexpected argument '--token' found" >&2
            exit 2
        fi
        if [ -n "${FAKE_HERDR_COLOR_ERROR:-}" ]; then
            echo '{"error":{"code":"workspace_not_found","message":"workspace w9 не найден"}}'
            exit 1
        fi
        exit 0 ;;
    "pane wait-output") exit 0 ;;
    "pane read") exit 0 ;;
    "agent start") exit 0 ;;
    "agent read") exit 0 ;;
    "workspace list") cat "$FAKE_DIR/ws.json" ;;
    "workspace close")
        jq --arg w "$3" '.result.workspaces |= map(select(.workspace_id != $w))' "$FAKE_DIR/ws.json" > "$FAKE_DIR/ws.tmp"
        mv "$FAKE_DIR/ws.tmp" "$FAKE_DIR/ws.json" ;;
    "tab list") echo '{"result":{"tabs":[{"tab_id":"t1"}]}}' ;;
    "tab close") exit 0 ;;
    "agent list") echo '{"result":{"agents":[]}}' ;;
    *) exit 0 ;;
esac
"""


class DispatchParentTest(unittest.TestCase):
    """Фальшивые тесты оснастки: только двойник herdr, без настоящих вызовов."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.root = self.dir / "root"
        (self.root / ".git").mkdir(parents=True)
        self.results = self.dir / "results"
        self.results.mkdir()
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        herdr = bin_dir / "herdr"
        herdr.write_text(FAKE_HERDR, encoding="utf-8")
        herdr.chmod(0o755)
        claude = bin_dir / "claude"
        claude.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        claude.chmod(0o755)
        self.user_cfg = self.dir / "user" / "config.toml"
        self.env = {
            **{
                k: v
                for k, v in os.environ.items()
                if not k.startswith("DUTY_") and k != "HERDR_WORKSPACE_ID"
            },
            "DUTY_CONFIG_USER": str(self.user_cfg),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HERDR_ENV": "1",
            "FAKE_DIR": str(self.dir),
            "DUTY_BUSY_DIR": str(self.dir / "busy"),
            "DUTY_SIGNALS_DIR": str(self.dir / "signals"),
        }
        self.env.pop("CLAUDE_PROJECT_DIR", None)
        self.write_ws()

    def write_ws(self) -> None:
        (self.dir / "ws.json").write_text(
            json.dumps({"result": {"workspaces": []}}), encoding="utf-8"
        )

    def project_config(self, symbols: list[str]) -> None:
        duty = self.root / ".duty"
        duty.mkdir(exist_ok=True)
        tasks = ", ".join(f'"{s}"' for s in symbols)
        (duty / "duty.toml").write_text(
            f'schema = 1\n\n[paths]\nresults = "{self.results}"\n\n'
            f"[symbols]\ntasks = [{tasks}]\n",
            encoding="utf-8",
        )

    def run_dispatch(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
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
            check=False,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def start_task(
        self,
        name: str = "tsk",
        model: str = "sonnet",
        herdr_ws_id: str | None = None,
        **env: str,
    ) -> subprocess.CompletedProcess[str]:
        args = [
            name,
            model,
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
        ]
        extra = {**env}
        if herdr_ws_id is not None:
            extra["HERDR_WORKSPACE_ID"] = herdr_ws_id
        return self.run_dispatch(*args, **extra)

    def herdr_log(self) -> str:
        log = self.dir / "herdr.log"
        return log.read_text(encoding="utf-8") if log.exists() else ""

    def create_calls(self) -> list[str]:
        return [
            x
            for x in self.herdr_log().splitlines()
            if x.startswith("workspace\tcreate\t")
        ]

    def service_block(self, name: str = "tsk") -> str:
        brief = self.results / name / "brief.md"
        return brief.read_text(encoding="utf-8") if brief.exists() else ""

    def service_lines(self, name: str = "tsk") -> dict[str, str]:
        """Возвращает словарь ключ → значение из строк вида «- ключ: `значение`»."""
        block = self.service_block(name)
        result = {}
        for m in re.finditer(r"^- ([^:]+): `([^`]*)`", block, re.MULTILINE):
            result[m.group(1)] = m.group(2)
        return result

    def herdr_get(self, parent: str | None, symbol: str | None = None, color: str | None = None) -> None:
        """Ответ workspace get двойника по форме публичного CLI:
        parent_workspace_id (None — поле отсутствует)."""
        ws: dict = {"workspace_id": "w9"}
        if parent is not None:
            ws["parent_workspace_id"] = parent
        tokens = {k: v for k, v in (("symbol", symbol), ("color", color)) if v}
        if tokens:
            ws["tokens"] = tokens
        (self.dir / "get.json").write_text(
            json.dumps({"result": {"workspace": ws}}), encoding="utf-8"
        )

    # ── Сценарии спецификации ──────────────────────────────────────────

    def test_parent_passed_from_main_session(self) -> None:
        """Scenario: Запуск задачи из главной сессии."""
        self.project_config(["🦊"])
        r = self.start_task(herdr_ws_id="wmain")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.create_calls()
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("--parent\twmain\t", calls[0])

    def test_parent_passed_from_worker_session(self) -> None:
        """Scenario: Запуск субагента из workspace задачи — DUTY_ROLE=worker
        больше не отменяет передачу родителя."""
        self.project_config(["🦊"])
        r = self.start_task(herdr_ws_id="wagent", DUTY_ROLE="worker")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.create_calls()
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("--parent\twagent\t", calls[0])
        self.assertNotIn("вложенность один уровень", r.stderr)

    def test_fallback_on_parent_nested(self) -> None:
        """Scenario: Сервер отклоняет вложенность — один повтор без --parent."""
        self.project_config(["🦊"])
        r = self.start_task(
            herdr_ws_id="wparent", FAKE_HERDR_PARENT_MODE="parent_nested"
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.create_calls()
        self.assertEqual(len(calls), 2, calls)
        self.assertIn("--parent\twparent\t", calls[0])
        self.assertNotIn("--parent", calls[1])
        self.assertIn("workspace_parent_nested", r.stderr)
        self.assertIn("workspace без родителя", r.stderr)

    def test_fallback_on_unknown_flag(self) -> None:
        """Scenario: CLI не знает флага --parent — код 2, один повтор."""
        self.project_config(["🦊"])
        r = self.start_task(
            herdr_ws_id="wparent", FAKE_HERDR_PARENT_MODE="no_parent_flag"
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.create_calls()
        self.assertEqual(len(calls), 2, calls)
        self.assertIn("--parent\twparent\t", calls[0])
        self.assertNotIn("--parent", calls[1])
        self.assertIn("unexpected argument", r.stderr)

    def test_fallback_on_workspace_not_found(self) -> None:
        """Scenario: Родитель исчез — workspace_not_found, один повтор."""
        self.project_config(["🦊"])
        r = self.start_task(
            herdr_ws_id="wgone", FAKE_HERDR_PARENT_MODE="workspace_not_found"
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.create_calls()
        self.assertEqual(len(calls), 2, calls)
        self.assertIn("--parent\twgone\t", calls[0])
        self.assertNotIn("--parent", calls[1])
        self.assertIn("workspace_not_found", r.stderr)

    def test_unknown_error_stops_with_code_1(self) -> None:
        """Scenario: Неизвестная ошибка сервера — код 1, повтора нет."""
        self.project_config(["🦊"])
        r = self.start_task(
            herdr_ws_id="wparent", FAKE_HERDR_PARENT_MODE="unknown_error"
        )
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        calls = self.create_calls()
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("--parent", calls[0])
        self.assertIn("internal_error", r.stderr)

    def test_no_herdr_workspace_id(self) -> None:
        """Scenario: Переменная не задана — create без --parent."""
        self.project_config(["🦊"])
        r = self.start_task()  # HERDR_WORKSPACE_ID не передан
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.create_calls()
        self.assertEqual(len(calls), 1, calls)
        self.assertNotIn("--parent", calls[0])
        self.assertIn("HERDR_WORKSPACE_ID не задан", r.stderr)

    def test_parent_accepted_and_confirmed(self) -> None:
        """Scenario: Родитель принят и подтверждён — workspace get
        раскрывает родителя, совпадающего с запрошенным."""
        self.project_config(["🦊"])
        self.herdr_get(parent="wmain")
        r = self.start_task(herdr_ws_id="wmain")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.create_calls()
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("--parent\twmain\t", calls[0])
        self.assertNotIn("workspace без родителя", r.stderr)

    def test_parent_not_revealed_in_get(self) -> None:
        """Scenario: Публичный ответ родителя не раскрывает — пометка
        неподтверждённости."""
        self.project_config(["🦊"])
        self.herdr_get(parent=None)  # поля parent_workspace_id нет
        r = self.start_task(herdr_ws_id="wmain")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("workspace без родителя", r.stderr)

    def test_parent_mismatch(self) -> None:
        """Scenario: Публичный ответ раскрывает иного родителя — расхождение."""
        self.project_config(["🦊"])
        self.herdr_get(parent="wother")
        r = self.start_task(herdr_ws_id="wmain")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("workspace без родителя", r.stderr)

    # ── Служебный блок ─────────────────────────────────────────────────

    def test_service_block_has_parent_requested_and_outcome_from_main(self) -> None:
        """Запрошенный родитель и итог связывания в служебном блоке для
        главной сессии."""
        self.project_config(["🦊"])
        self.herdr_get(parent="wmain")
        r = self.start_task(herdr_ws_id="wmain")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = self.service_lines()
        self.assertIn("запрошенный родитель", lines)
        self.assertEqual(lines["запрошенный родитель"], "wmain")
        self.assertIn("родитель установлен", lines)
        self.assertEqual(lines["родитель установлен"], "подтверждён: wmain")

    def test_service_block_has_parent_from_worker(self) -> None:
        """Запрошенный родитель из workspace агента, не корня цепочки."""
        self.project_config(["🦊"])
        self.herdr_get(parent="wagent")
        r = self.start_task(herdr_ws_id="wagent", DUTY_ROLE="worker")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = self.service_lines()
        self.assertEqual(lines["запрошенный родитель"], "wagent")

    def test_service_block_no_parent_var(self) -> None:
        """Когда HERDR_WORKSPACE_ID не задан — строки с пометками отсутствия."""
        self.project_config(["🦊"])
        r = self.start_task()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = self.service_lines()
        self.assertIn("запрошенный родитель", lines)
        self.assertIn("не задан", lines["запрошенный родитель"])
        self.assertIn("родитель установлен", lines)
        self.assertEqual(lines["родитель установлен"], "не запрашивался")

    def test_service_block_parent_refused(self) -> None:
        """Отказ с причиной — в строке «родитель установлен»."""
        self.project_config(["🦊"])
        r = self.start_task(
            herdr_ws_id="wparent", FAKE_HERDR_PARENT_MODE="parent_nested"
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = self.service_lines()
        self.assertEqual(lines["запрошенный родитель"], "wparent")
        self.assertEqual(lines["родитель установлен"], "отказ: workspace_parent_nested")

    def test_service_block_parent_not_confirmed(self) -> None:
        """Herder принял --parent, но get не раскрывает родителя — неподтверждённость."""
        self.project_config(["🦊"])
        self.herdr_get(parent=None)
        r = self.start_task(herdr_ws_id="wmain")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = self.service_lines()
        self.assertEqual(lines["запрошенный родитель"], "wmain")
        self.assertIn("неподтверждённость", lines["родитель установлен"])

    def test_service_block_parent_mismatch_recorded(self) -> None:
        """Расхождение: get показал другого родителя."""
        self.project_config(["🦊"])
        self.herdr_get(parent="wother")
        r = self.start_task(herdr_ws_id="wmain")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = self.service_lines()
        self.assertEqual(lines["запрошенный родитель"], "wmain")
        self.assertIn("расхождение", lines["родитель установлен"])
        self.assertIn("wmain", lines["родитель установлен"])
        self.assertIn("wother", lines["родитель установлен"])

    # ── Существующие строки не меняются ─────────────────────────────────

    def test_existing_service_lines_unchanged(self) -> None:
        """Строки workspace, символ, панель, агент, модель и остальные
        остаются на месте."""
        self.project_config(["🦊"])
        r = self.start_task(herdr_ws_id="wmain")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = self.service_lines()
        for key in (
            "workspace",
            "символ workspace",
            "проект",
            "панель агента",
            "агент herdr и сессия Claude",
            "главная сессия для SendMessage",
            "каталог плагина",
            "каталог задачи",
            "держатель реестра занятости",
        ):
            self.assertIn(key, lines, f"отсутствует строка «{key}»")

    # ── Цепочка восстанавливается ──────────────────────────────────────

    def test_chain_recoverable_from_briefs(self) -> None:
        """Scenario: Цепочка запусков восстанавливается по запискам.
        Три уровня: главная → W1 (агент, принят) → W2 (отказ) → W3 (принят)."""
        self.project_config(["🦊", "🐻", "🦄"])

        # Уровень 1: главная сессия → W1 (агент)
        self.herdr_get(parent="wmain")
        r = self.start_task("l1", herdr_ws_id="wmain")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines1 = self.service_lines("l1")
        self.assertEqual(lines1["запрошенный родитель"], "wmain")
        self.assertEqual(lines1["родитель установлен"], "подтверждён: wmain")

        # Уровень 2: агент W1 → W2 (отказ — parent_nested)
        (self.dir / "agent_gone").touch()
        r = self.start_task(
            "l2", herdr_ws_id="w1froml1", DUTY_ROLE="worker",
            FAKE_HERDR_PARENT_MODE="parent_nested",
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines2 = self.service_lines("l2")
        self.assertEqual(lines2["запрошенный родитель"], "w1froml1")
        self.assertIn("отказ: workspace_parent_nested", lines2["родитель установлен"])

        # Уровень 3: агент W2 → W3 (принят)
        (self.dir / "agent_gone").touch()
        self.herdr_get(parent="w2froml2")
        r = self.start_task(
            "l3", herdr_ws_id="w2froml2", DUTY_ROLE="worker",
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines3 = self.service_lines("l3")
        self.assertEqual(lines3["запрошенный родитель"], "w2froml2")
        self.assertEqual(lines3["родитель установлен"], "подтверждён: w2froml2")

    # ── Отсутствие дублирования workspace/агента ────────────────────────

    def test_no_duplicate_workspace_on_fallback(self) -> None:
        """При запасном ходе создаётся ровно один workspace — второй create
        без --parent, а не два workspace."""
        self.project_config(["🦊"])
        r = self.start_task(
            herdr_ws_id="wparent", FAKE_HERDR_PARENT_MODE="parent_nested"
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # Первый create вернул ошибку (workspace не создан), второй создал w9.
        calls = self.create_calls()
        self.assertEqual(len(calls), 2, calls)
        # workspace list должен содержать ровно один workspace
        ws_json = json.loads((self.dir / "ws.json").read_text(encoding="utf-8"))
        self.assertEqual(len(ws_json["result"]["workspaces"]), 1)
        # В ответе — один workspace
        self.assertIn("workspace=w9", r.stdout)

    def test_only_one_agent_started(self) -> None:
        """Агент запускается один раз, даже при запасном ходе."""
        self.project_config(["🦊"])
        r = self.start_task(
            herdr_ws_id="wparent", FAKE_HERDR_PARENT_MODE="parent_nested"
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        starts = [
            x
            for x in self.herdr_log().splitlines()
            if x.startswith("agent\tstart\t")
        ]
        self.assertEqual(len(starts), 1, f"agent start вызван {len(starts)} раз")

    # ── Отсутствие переменной обрабатывается явно ───────────────────────

    def test_empty_herdr_workspace_id_treated_as_unset(self) -> None:
        """Пустая строка HERDR_WORKSPACE_ID — как отсутствие переменной."""
        self.project_config(["🦊"])
        r = self.start_task(herdr_ws_id="")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.create_calls()
        self.assertEqual(len(calls), 1, calls)
        self.assertNotIn("--parent", calls[0])
        lines = self.service_lines()
        self.assertIn("не задан", lines["запрошенный родитель"])


if __name__ == "__main__":
    unittest.main()