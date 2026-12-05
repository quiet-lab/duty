"""Сводка тикетов `tickets.py`: группы, перекрытия, дубли, фильтр, отчёт.

Запуск: `python3 -I scripts/tests/test_tickets.py`. Сети нет: выгрузка —
`tickets-sample.json` рядом (вымышленная выгрузка Jira с двумя
синтетическими дублями), Jira — сервер на 127.0.0.1 внутри теста.
"""

import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

SCRIPTS = Path(__file__).resolve().parents[1]
SAMPLE = Path(__file__).with_name("tickets-sample.json")

TICKETS_TOML = """
[tickets]
project = "DEMO"
labels = ["claude"]
review_label = "claude-review-defects"
unclear_labels = ["to_discuss", "investigate", "needs-tests", "устарело"]
unclear_words = ["Исследовать", "Ресерч"]
check_statuses = ["To Test", "To Fix"]
stale_days = 14
status_order = ["В работе", "To Test", "To Fix", "Backlog"]
order = ["Каталог", "Оплата", "Доставка", "Интерфейс", "Производительность", "Тесты"]

[[tickets.groups]]
name = "Каталог"
pattern = 'витрин|product catalog|карточк[аи] товар'

[[tickets.groups]]
name = "Доставка"
pattern = 'доставк|курьер|логистик'

[[tickets.groups]]
name = "Тесты"
pattern = 'тест|e2e'

[[tickets.groups]]
name = "Оплата"
pattern = 'оплат|payment|checkout'

[[tickets.groups]]
name = "Интерфейс"
pattern = 'интерфейс|ui\\b|дашборд'

[[tickets.groups]]
name = "Производительность"
pattern = ''

[tickets.overrides]
"DEMO-18" = "Производительность"
"DEMO-15" = "Прочее"
"DEMO-55" = "модуль скидок"
"""


def load_module():
    spec = importlib.util.spec_from_file_location("tickets", SCRIPTS / "tickets.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / ".duty").mkdir()
        self.env = {
            **os.environ,
            "DUTY_PROJECT": str(self.root),
            "DUTY_CONFIG_USER": str(self.root / "none.toml"),
            "DUTY_RESULTS_DIR": str(self.root / "results"),
            "HOME": str(self.root),
        }

    def write_config(self, jira: str, tickets: str = TICKETS_TOML) -> None:
        (self.root / ".duty" / "duty.toml").write_text(
            "schema = 1\n" + jira + tickets, encoding="utf-8"
        )

    def run_script(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", str(SCRIPTS / "tickets.py"), *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )


class ClassifyTest(Base):
    """Разбор на уровне модуля: конфигурация читается из временного корня."""

    def setUp(self) -> None:
        super().setUp()
        self.write_config('[jira]\nurl = "https://jira.example"\n')
        self.mod = load_module()
        self.mod.dutylib.config.cache_clear()
        self.cfg = self.mod.config(str(self.root))
        self.rules = self.mod.Rules(self.cfg)
        self.t = json.loads(SAMPLE.read_text(encoding="utf-8"))
        for v in self.t.values():
            v.setdefault("dup_links", [])
            self.rules.classify(v)

    def test_groups_by_priority(self) -> None:
        g = {k: v["g"] for k, v in self.t.items()}
        self.assertEqual(g["DEMO-52"], "Каталог")
        self.assertEqual(g["DEMO-41"], "Каталог")
        self.assertEqual(g["DEMO-33"], "Доставка")
        self.assertEqual(g["DEMO-31"], "Доставка")
        self.assertEqual(g["DEMO-36"], "Оплата")
        self.assertEqual(g["DEMO-26"], "Интерфейс")
        # «тест» и «оплат» в заголовке — первой подходит группа выше по списку.
        self.assertEqual(g["DEMO-29"], "Тесты")
        # В начале описания — «интерфейс»: участвует и описание.
        self.assertEqual(g["DEMO-24"], "Интерфейс")

    def test_overrides(self) -> None:
        self.assertEqual(self.t["DEMO-18"]["g"], "Производительность")
        self.assertEqual(self.t["DEMO-15"]["g"], "Прочее")
        review = "Замечания ревью (claude-review-defects)"
        self.assertEqual(self.t["DEMO-55"]["g"], review)
        self.assertEqual(self.t["DEMO-55"]["a"], "модуль скидок")
        self.assertEqual(self.t["DEMO-50"]["g"], review)
        self.assertEqual(self.t["DEMO-50"]["a"], "Каталог")
        self.assertEqual(self.t["DEMO-52"]["a"], "")

    def test_group_order(self) -> None:
        order = self.rules.group_order(sorted({v["g"] for v in self.t.values()}))
        self.assertEqual(
            order,
            [
                "Каталог",
                "Оплата",
                "Доставка",
                "Интерфейс",
                "Производительность",
                "Тесты",
                "Прочее",
                "Замечания ревью (claude-review-defects)",
            ],
        )

    def test_duplicates(self) -> None:
        self.assertEqual(
            self.mod.duplicates(self.t),
            [
                (["DEMO-36", "DEMO-58"], "одинаковый заголовок"),
                (["DEMO-41", "DEMO-44"], "связь «дубль»"),
            ],
        )

    def test_unclear_reasons(self) -> None:
        reason = {k: self.rules.unclear_reason(v) for k, v in self.t.items()}
        self.assertEqual(reason["DEMO-21"], "needs-tests, устарело")
        self.assertEqual(reason["DEMO-22"], "исследование/проверка")
        self.assertEqual(reason["DEMO-15"], "расплывчатая постановка")
        self.assertEqual(reason["DEMO-52"], "")
        self.assertEqual(reason["DEMO-55"], "")

    def test_filter(self) -> None:
        f = self.mod.apply_filter
        self.assertEqual(sorted(f(self.t, "demo-47")), ["DEMO-47"])
        self.assertEqual(
            sorted(f(self.t, "каталог")),
            ["DEMO-39", "DEMO-41", "DEMO-44", "DEMO-47", "DEMO-50", "DEMO-52"],
        )
        self.assertIn("DEMO-55", f(self.t, "модуль скидок"))

    def test_stale(self) -> None:
        report = self.mod.Report(self.t, self.rules, "")
        self.assertEqual(
            report.stale(dt.date(2026, 11, 20)),
            [
                ("DEMO-31", 18),
                ("DEMO-33", 19),
                ("DEMO-47", 14),
                ("DEMO-58", 49),
            ],
        )
        self.assertEqual(report.stale(dt.date(2026, 10, 10)), [])

    def test_stale_age_from_status_entry(self) -> None:
        # DEMO-58 обновлён 2026-11-18, но в статусе с 2026-10-02.
        report = self.mod.Report(self.t, self.rules, "")
        days = dict(report.stale(dt.date(2026, 11, 20)))
        self.assertEqual(days["DEMO-58"], 49)
        self.assertEqual(dict(report.stale(dt.date(2026, 11, 9)))["DEMO-58"], 38)

    def test_default_jql(self) -> None:
        self.assertEqual(
            self.mod.default_jql(self.cfg),
            'project = "DEMO" AND resolution = Unresolved AND (assignee = currentUser()'
            ' OR (assignee is EMPTY AND (reporter = currentUser() OR labels in ("claude"))))',
        )
        self.assertEqual(
            self.mod.all_jql(self.cfg), 'project = "DEMO" AND resolution = Unresolved'
        )


class ScriptTest(Base):
    def test_without_jira_section(self) -> None:
        self.write_config("")
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(
            r.stdout, "в .duty/duty.toml нет раздела [jira]: тикеты не проверено\n"
        )

    def test_without_token_file(self) -> None:
        self.write_config('[jira]\nurl = "http://127.0.0.1:9"\n')
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("[jira]: token_file не задан — тикеты не проверено", r.stdout)

    def test_all_without_project(self) -> None:
        self.write_config('[jira]\nurl = "http://x"\n', "")
        r = self.run_script("all")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("[tickets]: project не задан", r.stdout)

    def test_report_from_sample(self) -> None:
        self.write_config('[jira]\nurl = "https://jira.example"\n')
        r = self.run_script("--from-json", str(SAMPLE), "--today", "2026-11-20")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("| Каталог | 5 | 2 | 1 | 0 | 2 |", r.stdout)
        self.assertIn("| Всего | 19 |", r.stdout)
        self.assertIn("вероятных дублей 2", r.stdout)
        path = Path(r.stdout.strip().splitlines()[-1].removeprefix("Отчёт: "))
        self.assertEqual(path.parent, self.root / "results" / "tickets")
        self.assertFalse(path.with_suffix(".json").exists())
        text = path.read_text(encoding="utf-8")
        heads = [line for line in text.splitlines() if line.startswith("## ")]
        self.assertEqual(
            heads,
            [
                "## Каталог (5)",
                "## Оплата (3)",
                "## Доставка (2)",
                "## Интерфейс (2)",
                "## Производительность (1)",
                "## Тесты (1)",
                "## Прочее (3)",
                "## Замечания ревью (claude-review-defects) (2)",
                "## Сводка",
                "## Для обсуждения",
            ],
        )
        self.assertIn(
            "| [DEMO-55](https://jira.example/browse/DEMO-55) | Задача | Backlog |",
            text,
        )
        self.assertIn(
            "| Ключ | Тип | Статус | Назначен | Суть | Функционал находок |", text
        )
        self.assertIn("### Вероятные дубли", text)
        self.assertIn("### В «To Test» и «To Fix» дольше 14 дн.", text)
        self.assertIn(
            "DEMO-33](https://jira.example/browse/DEMO-33) To Fix, 19 дн.", text
        )
        # Внутри группы: по порядку статусов, затем по номеру убыванием.
        rec = text.split("## Каталог (5)")[1].split("## Оплата")[0]
        keys = [
            line.split("[")[1].split("]")[0]
            for line in rec.splitlines()
            if line.startswith("| [")
        ]
        self.assertEqual(keys, ["DEMO-52", "DEMO-39", "DEMO-47", "DEMO-44", "DEMO-41"])

    def test_filter_argument(self) -> None:
        self.write_config('[jira]\nurl = "https://jira.example"\n')
        r = self.run_script("витрин", "--from-json", str(SAMPLE))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("| Всего | 4 |", r.stdout)


class ReviewFixesTest(Base):
    """Неверные входы — одна строка без трассировки; отчёт не перезаписывается."""

    def one_ticket(self, **fields) -> Path:
        t = {
            "key": "DEMO-1",
            "summary": "Витрина | экран",
            "status": "To Test",
            "type": "Задача",
            "labels": [],
            "assignee": None,
            "updated": "2026-11-01",
            "desc": "",
            **fields,
        }
        path = self.root / "one.json"
        path.write_text(json.dumps({"DEMO-1": t}, ensure_ascii=False), encoding="utf-8")
        return path

    def test_bad_pattern(self) -> None:
        bad = TICKETS_TOML.replace(
            "'витрин|product catalog|карточк[аи] товар'", "'витрин('"
        )
        self.write_config('[jira]\nurl = "https://jira.example"\n', bad)
        r = self.run_script("--from-json", str(SAMPLE))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("группа «Каталог»: pattern", r.stdout)
        r = subprocess.run(
            [sys.executable, "-I", str(SCRIPTS / "duty_config.py"), "check"],
            cwd=self.root,
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )
        self.assertIn("tickets.groups «Каталог»: pattern", r.stdout + r.stderr)

    def test_pattern_ignores_case(self) -> None:
        upper = TICKETS_TOML.replace(
            "'витрин|product catalog|карточк[аи] товар'", "'ВИТРИН'"
        )
        self.write_config('[jira]\nurl = "https://jira.example"\n', upper)
        r = self.run_script("--from-json", str(self.one_ticket()))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("| Каталог | 1 |", r.stdout)

    def test_bad_today_and_export(self) -> None:
        self.write_config('[jira]\nurl = "https://jira.example"\n')
        r = self.run_script("--from-json", str(SAMPLE), "--today", "2026/11/20")
        self.assertEqual(r.returncode, 2)
        self.assertIn("ГГГГ-ММ-ДД", r.stderr)
        bad = self.root / "bad.json"
        bad.write_text("[1, 2]", encoding="utf-8")
        r = self.run_script("--from-json", str(bad))
        self.assertEqual(r.returncode, 2)
        self.assertIn("выгрузка", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertNotIn("Jira недоступна", r.stdout)

    def test_cells_escaped_and_no_overwrite(self) -> None:
        self.write_config('[jira]\nurl = "https://jira.example"\n')
        one = self.one_ticket(status="To | Test", assignee="Иванов | Иван")
        paths = []
        for _ in range(2):
            r = self.run_script("--from-json", str(one))
            self.assertEqual(r.returncode, 0, r.stderr)
            paths.append(r.stdout.strip().splitlines()[-1].removeprefix("Отчёт: "))
        self.assertNotEqual(paths[0], paths[1])
        text = Path(paths[1]).read_text(encoding="utf-8")
        row = next(x for x in text.splitlines() if x.startswith("| [DEMO-1]"))
        self.assertEqual(row.count("|"), 6, row)

    def test_title_and_link_pair_counted_once(self) -> None:
        mod = load_module()
        t = {
            "DEMO-1": {"summary": "Один и тот же", "dup_links": ["DEMO-2"]},
            "DEMO-2": {"summary": "Один  и тот же!", "dup_links": ["DEMO-1"]},
        }
        self.assertEqual(
            mod.duplicates(t), [(["DEMO-1", "DEMO-2"], "одинаковый заголовок")]
        )


class FakeJira(BaseHTTPRequestHandler):
    pages: ClassVar[list[tuple[int, dict]]] = []
    seen: ClassVar[list[str]] = []
    responder: ClassVar[Callable[[str], tuple[int, dict]] | None] = None

    def do_GET(self) -> None:
        FakeJira.seen.append(self.path + " " + self.headers.get("Authorization", ""))
        if FakeJira.responder is not None:
            code, body = FakeJira.responder(self.path)
        else:
            code, body = FakeJira.pages[
                min(len(FakeJira.seen), len(FakeJira.pages)) - 1
            ]
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        pass


def issue(key: str, summary: str) -> dict:
    return {
        "key": key,
        "fields": {
            "summary": summary,
            "status": {"name": "Backlog"},
            "issuetype": {"name": "Задача"},
            "labels": [],
            "assignee": None,
            "updated": "2026-11-01T10:00:00.000+0300",
            "description": None,
            "issuelinks": [
                {"type": {"name": "Duplicate"}, "outwardIssue": {"key": "DEMO-2"}}
            ]
            if key == "DEMO-1"
            else [],
        },
    }


class JiraTest(Base):
    def serve(self, pages: list[tuple[int, dict]]) -> None:
        FakeJira.pages = pages
        FakeJira.seen = []
        FakeJira.responder = None
        self.addCleanup(setattr, FakeJira, "responder", None)
        server = HTTPServer(("127.0.0.1", 0), FakeJira)
        self.port = server.server_port
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        (self.root / "token").write_text("secret-token\n", encoding="utf-8")
        self.write_config(
            f'[jira]\nurl = "http://127.0.0.1:{server.server_port}"\ntoken_file = "token"\n'
        )

    def test_denied_stops_without_retry(self) -> None:
        self.serve([(401, {})])
        r = self.run_script()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("ОСТАНОВКА: Jira ответил 401", r.stdout)
        self.assertEqual(len(FakeJira.seen), 1)
        self.assertNotIn("secret-token", r.stdout + r.stderr)

    def test_pages_and_export(self) -> None:
        self.serve(
            [
                (200, {"total": 2, "issues": [issue("DEMO-1", "Первый")]}),
                (200, {"total": 2, "issues": [issue("DEMO-2", "Второй")]}),
            ]
        )
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(FakeJira.seen), 2)
        self.assertIn("startAt=1", FakeJira.seen[1])
        self.assertTrue(FakeJira.seen[0].endswith("Bearer secret-token"))
        self.assertIn("вероятных дублей 1", r.stdout)
        path = Path(r.stdout.strip().splitlines()[-1].removeprefix("Отчёт: "))
        export = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(export), ["DEMO-1", "DEMO-2"])
        self.assertEqual(export["DEMO-1"]["dup_links"], ["DEMO-2"])
        self.assertNotIn("secret-token", r.stdout + r.stderr)

    def test_duplicate_link_types_from_config(self) -> None:
        item = issue("DEMO-1", "Первый")
        item["fields"]["issuelinks"][0]["type"]["name"] = "Relates"
        self.serve([(200, {"total": 1, "issues": [item]})])
        self.write_config(
            f'[jira]\nurl = "http://127.0.0.1:{self.port}"\ntoken_file = "token"\n',
            TICKETS_TOML.replace(
                "[tickets]\n", '[tickets]\nduplicate_links = ["Relates"]\n'
            ),
        )
        r = self.run_script("--root", str(self.root))
        self.assertEqual(r.returncode, 0, r.stderr)
        path = Path(r.stdout.strip().splitlines()[-1].removeprefix("Отчёт: "))
        export = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(export["DEMO-1"]["dup_links"], ["DEMO-2"])

    def test_default_link_type_ignores_other_types(self) -> None:
        item = issue("DEMO-1", "Первый")
        item["fields"]["issuelinks"][0]["type"]["name"] = "Relates"
        self.serve([(200, {"total": 1, "issues": [item]})])
        r = self.run_script()
        path = Path(r.stdout.strip().splitlines()[-1].removeprefix("Отчёт: "))
        export = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(export["DEMO-1"]["dup_links"], [])

    def test_status_since_from_changelog(self) -> None:
        item = issue("DEMO-1", "Первый")
        item["fields"]["created"] = "2026-09-01T10:00:00.000+0300"
        item["changelog"] = {
            "histories": [
                {
                    "created": "2026-09-05T10:00:00.000+0300",
                    "items": [{"field": "status"}],
                },
                {
                    "created": "2026-10-10T10:00:00.000+0300",
                    "items": [{"field": "status"}],
                },
                {
                    "created": "2026-10-30T10:00:00.000+0300",
                    "items": [{"field": "labels"}],
                },
            ]
        }
        mod = load_module()
        self.assertEqual(mod.normalize(item, [])["status_since"], "2026-10-10")
        item["changelog"] = {}
        self.assertEqual(mod.normalize(item, [])["status_since"], "2026-09-01")

    def test_changelog_not_requested_without_check_statuses(self) -> None:
        self.serve([(200, {"total": 1, "issues": [issue("DEMO-1", "Первый")]})])
        self.run_script()
        self.assertEqual(len(FakeJira.seen), 1)
        self.assertNotIn("expand", FakeJira.seen[0])

    def test_history_400_falls_back_to_created(self) -> None:
        """400 на пакет и на одиночный запрос — возраст по `created` и предупреждение."""
        waiting = issue("DEMO-2", "Второй")
        waiting["fields"]["status"] = {"name": "To Test"}
        waiting["fields"]["created"] = "2026-09-01T10:00:00.000+0300"
        self.serve(
            [
                (200, {"total": 1, "issues": [waiting]}),
                (400, {"errorMessages": ["Issue does not exist"]}),
            ]
        )
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        # основной запрос и пакет из одного ключа с 400: повторять нечего
        self.assertEqual(len(FakeJira.seen), 2)
        self.assertIn("400 на историю DEMO-2", r.stderr)
        path = Path(r.stdout.strip().splitlines()[-1].removeprefix("Отчёт: "))
        export = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(export["DEMO-2"]["status_since"], "2026-09-01")

    def test_history_400_batch_retries_per_key(self) -> None:
        """Один ключ пакета даёт 400: остальные получают свою историю, в stderr предупреждение."""

        def waiting(key: str) -> dict:
            item = issue(key, key)
            item["fields"]["status"] = {"name": "To Test"}
            item["fields"]["created"] = "2026-09-01T10:00:00.000+0300"
            return item

        good = waiting("DEMO-2")
        good["changelog"] = {
            "histories": [
                {
                    "created": "2026-10-10T10:00:00.000+0300",
                    "items": [{"field": "status"}],
                }
            ]
        }
        self.serve(
            [
                (200, {"total": 2, "issues": [waiting("DEMO-2"), waiting("DEMO-3")]}),
                (400, {"errorMessages": ["Issue does not exist"]}),
                (200, {"total": 1, "issues": [good]}),
                (400, {"errorMessages": ["Issue does not exist"]}),
            ]
        )
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(FakeJira.seen), 4)
        self.assertIn("DEMO-2%2C+DEMO-3", FakeJira.seen[1])
        self.assertIn("DEMO-2", FakeJira.seen[2])
        self.assertNotIn("DEMO-3", FakeJira.seen[2])
        self.assertIn("400 на историю пакета (DEMO-2, DEMO-3)", r.stderr)
        self.assertIn("400 на историю DEMO-3", r.stderr)
        path = Path(r.stdout.strip().splitlines()[-1].removeprefix("Отчёт: "))
        export = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(export["DEMO-2"]["status_since"], "2026-10-10")
        self.assertEqual(export["DEMO-3"]["status_since"], "2026-09-01")

    def test_history_400_all_keys_request_fault_stops_fast(self) -> None:
        """400 на каждый запрос истории (ошибка запроса, не ключей): повтор
        прекращается за малое число запросов с одной строкой предупреждения
        об остановке (плюс строка о пакете)."""
        items = []
        for n in range(2, 12):
            item = issue(f"DEMO-{n}", f"Т{n}")
            item["fields"]["status"] = {"name": "To Test"}
            item["fields"]["created"] = "2026-09-01T10:00:00.000+0300"
            items.append(item)
        bad = (400, {"errorMessages": ["Bad request"]})
        self.serve([(200, {"total": 10, "issues": items}), bad])
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        # основной, пакет, полупакет, пара, два одиночных, два контрольных:
        # не зависит от числа ключей
        self.assertLessEqual(len(FakeJira.seen), 8)
        self.assertIn("ошибка запроса", r.stderr)
        self.assertEqual(len(r.stderr.strip().splitlines()), 2, r.stderr)
        path = Path(r.stdout.strip().splitlines()[-1].removeprefix("Отчёт: "))
        export = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(export["DEMO-11"]["status_since"], "2026-09-01")

    def test_history_400_two_deleted_in_row_do_not_hide_the_rest(self) -> None:
        """duty-merge п. 8: два подряд удалённых ключа не останавливают повтор:
        ключи после них получают свою историю (деление пакета пополам)."""
        self.deleted_in_row({"DEMO-3", "DEMO-4"})

    def test_history_400_first_two_deleted_do_not_hide_the_rest(self) -> None:
        """Удалены первые два ключа пакета, успешного одиночного ответа ещё нет:
        контрольные запросы показывают, что запрос корректен."""
        self.deleted_in_row({"DEMO-2", "DEMO-3"})

    def deleted_in_row(self, deleted: set[str]) -> None:
        items = []
        for n in range(2, 7):
            item = issue(f"DEMO-{n}", f"Т{n}")
            item["fields"]["status"] = {"name": "To Test"}
            item["fields"]["created"] = "2026-09-01T10:00:00.000+0300"
            items.append(item)

        def responder(path: str) -> tuple[int, dict]:
            query = parse_qs(urlsplit(path).query)
            if "expand" not in query:
                return 200, {"total": len(items), "issues": items}
            keys = re.findall(r"DEMO-\d+", query["jql"][0])
            if deleted & set(keys):
                return 400, {"errorMessages": ["Issue does not exist"]}
            found = []
            for key in keys:
                item = issue(key, key)
                item["fields"]["status"] = {"name": "To Test"}
                item["changelog"] = {
                    "histories": [
                        {
                            "created": "2026-10-10T10:00:00.000+0300",
                            "items": [{"field": "status"}],
                        }
                    ]
                }
                found.append(item)
            return 200, {"total": len(found), "issues": found}

        self.serve([])
        FakeJira.responder = responder
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        path = Path(r.stdout.strip().splitlines()[-1].removeprefix("Отчёт: "))
        export = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        for key in sorted({"DEMO-2", "DEMO-3", "DEMO-4", "DEMO-5", "DEMO-6"} - deleted):
            self.assertEqual(export[key]["status_since"], "2026-10-10", key)
        for key in sorted(deleted):
            self.assertEqual(export[key]["status_since"], "2026-09-01", key)

    def test_history_403_still_stops(self) -> None:
        waiting = issue("DEMO-2", "Второй")
        waiting["fields"]["status"] = {"name": "To Test"}
        self.serve([(200, {"total": 1, "issues": [waiting]}), (403, {})])
        r = self.run_script()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("ОСТАНОВКА: Jira ответил 403", r.stdout)

    def test_changelog_only_for_tickets_in_check_statuses(self) -> None:
        # История нужна только для возраста в статусе проверки: основной запрос
        # идёт без expand, история запрашивается по ключам тикетов в статусе
        # из check_statuses.
        waiting = issue("DEMO-2", "Второй")
        waiting["fields"]["status"] = {"name": "To Test"}
        waiting["fields"]["created"] = "2026-09-01T10:00:00.000+0300"
        with_history = {
            **waiting,
            "changelog": {
                "histories": [
                    {
                        "created": "2026-10-10T10:00:00.000+0300",
                        "items": [{"field": "status"}],
                    }
                ]
            },
        }
        self.serve(
            [
                (200, {"total": 2, "issues": [issue("DEMO-1", "Первый"), waiting]}),
                (200, {"total": 1, "issues": [with_history]}),
            ]
        )
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(FakeJira.seen), 2)
        self.assertNotIn("expand", FakeJira.seen[0])
        self.assertIn("expand=changelog", FakeJira.seen[1])
        self.assertIn("DEMO-2", FakeJira.seen[1])
        self.assertNotIn("DEMO-1", FakeJira.seen[1])
        path = Path(r.stdout.strip().splitlines()[-1].removeprefix("Отчёт: "))
        export = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(export["DEMO-2"]["status_since"], "2026-10-10")


if __name__ == "__main__":
    unittest.main()
