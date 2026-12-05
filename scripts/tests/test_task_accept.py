"""Приёмка задачи, задержка и перечень непринятых: `task_trees.py accept`, `hold`, `pending`, `record`.

Песочница: «origin» — голый репозиторий в каталоге теста, каталог задачи
и worktree — временные; сети, herdr и настоящих каталогов задач нет.
Запуск: `python3 -I scripts/tests/test_task_accept.py`.
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
TREES = SCRIPTS / "task_trees.py"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}


def load_trees() -> ModuleType:
    """task_trees.py в процессе теста: подмена шага между проверкой и уборкой."""
    spec = importlib.util.spec_from_file_location("task_trees_t", TREES)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        env={**os.environ, **GIT_ENV},
        check=False,
    )
    if r.returncode != 0:
        raise AssertionError(f"git {args}: {r.stderr}")
    return r.stdout.strip()


class AcceptBase(unittest.TestCase):
    """Репозиторий `repo` с origin (origin/HEAD — main), проект `proj`, задача `tsk`."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.origin = self.base / "origin.git"
        self.repo = self.base / "repo"
        git(self.base, "init", "--bare", "-b", "main", str(self.origin))
        git(self.base, "init", "-b", "main", str(self.repo))
        self.commit(self.repo, "a.txt", "a\n")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-u", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")
        self.common = self.repo / ".git"
        self.root = self.base / "proj"
        (self.root / ".git").mkdir(parents=True)
        self.results = self.base / "results"
        self.task = self.make_task("tsk")
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("DUTY_")},
            **GIT_ENV,
            "DUTY_CONFIG_USER": str(self.base / "no-user-config.toml"),
            "DUTY_SIGNALS_DIR": str(self.base / "signals"),
            "DUTY_RESULTS_DIR": str(self.results),
        }
        self.env.pop("CLAUDE_PROJECT_DIR", None)

    def make_task(
        self, name: str, step: str = "завершено", ledger: bool = True
    ) -> Path:
        task = self.results / name
        task.mkdir(parents=True)
        (task / "brief.md").write_text(f"# Задача {name}\n", encoding="utf-8")
        (task / "state.md").write_text(f"Шаг: {step}\n", encoding="utf-8")
        (task / "report.md").write_text("# Итог\n\nСделано.\n", encoding="utf-8")
        if ledger:
            (task / "created.jsonl").write_text("", encoding="utf-8")
        return task

    def ledger(self, task: Path, **entry: str) -> None:
        with (task / "created.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({**entry, "by": "record", "at_ms": 1}) + "\n")

    def commit(self, tree: Path, name: str, text: str) -> str:
        (tree / name).write_text(text, encoding="utf-8")
        git(tree, "add", name)
        git(tree, "commit", "-m", name)
        return git(tree, "rev-parse", "HEAD")

    def outside_worktree(self, branch: str) -> Path:
        """Worktree вне каталога задачи, записанный в учёт."""
        path = self.base / "wt" / branch
        git(self.repo, "worktree", "add", "-b", branch, str(path), "main")
        self.ledger(
            self.task,
            kind="worktree",
            path=str(path),
            repo=str(self.common),
            branch=branch,
        )
        return path

    def run_trees(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", str(TREES), *args],
            capture_output=True,
            text=True,
            env=self.env,
            cwd=self.base,
            check=False,
        )

    def accept(
        self, task: Path | None = None, apply: bool = True
    ) -> subprocess.CompletedProcess[str]:
        args = ["accept", str(task or self.task), "--root", str(self.root)]
        return self.run_trees(*args, *(["--apply"] if apply else []))

    def pending(self) -> subprocess.CompletedProcess[str]:
        return self.run_trees(
            "pending",
            "--json",
            "--results",
            str(self.results),
            "--root",
            str(self.root),
        )

    def pending_rows(self) -> dict[str, dict[str, str]]:
        return {r["task"]: r for r in json.loads(self.pending().stdout)}

    def branches(self) -> list[str]:
        return git(self.repo, "branch", "--format=%(refname:short)").split()


class AcceptRefusalTest(AcceptBase):
    def test_dirty_worktree_refused(self) -> None:
        wt = self.outside_worktree("feat")
        (wt / "a.txt").write_text("changed\n", encoding="utf-8")
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"finding=worktree\t{wt}\tdirty", r.stdout)
        self.assertIn("refused=tsk", r.stdout)
        self.assertNotIn("removed=", r.stdout)
        self.assertTrue(wt.is_dir())
        self.assertTrue(self.task.is_dir())

    def test_unpushed_commit_refused(self) -> None:
        wt = self.outside_worktree("feat")
        self.commit(wt, "f.txt", "feature\n")
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"finding=worktree\t{wt}", r.stdout)
        self.assertNotIn("removed=", r.stdout)
        self.assertTrue((wt / "f.txt").is_file())
        self.assertIn("feat", self.branches())

    def test_unpushed_local_branch_refused(self) -> None:
        git(self.repo, "branch", "side", "main")
        git(self.repo, "checkout", "side")
        self.commit(self.repo, "s.txt", "side\n")
        git(self.repo, "checkout", "main")
        self.ledger(self.task, kind="branch", repo=str(self.common), branch="side")
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"finding=branch\t{self.common}:side", r.stdout)
        self.assertIn("side", self.branches())

    def test_branch_checked_out_outside_task_refused(self) -> None:
        other = self.base / "other"
        git(self.repo, "worktree", "add", "-b", "shared", str(other), "main")
        self.ledger(self.task, kind="branch", repo=str(self.common), branch="shared")
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("вне перечня задачи", r.stdout)
        self.assertTrue(other.is_dir())

    def test_running_task_refused_and_not_listed(self) -> None:
        running = self.make_task("run", step="3 — код")
        r = self.accept(running)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("finding=задача\trun\tидёт", r.stdout)
        self.assertTrue(running.is_dir())
        self.assertNotIn("run", self.pending_rows())

    def test_task_without_report_not_listed(self) -> None:
        (self.task / "report.md").unlink()
        self.assertEqual(self.pending().returncode, 0)
        self.assertNotIn("tsk", self.pending_rows())


class AcceptRemovalTest(AcceptBase):
    def test_commit_in_target_under_other_hash_is_accepted(self) -> None:
        wt = self.outside_worktree("feat")
        own = self.commit(wt, "f.txt", "feature\n")
        self.commit(self.repo, "other.txt", "other\n")
        git(self.repo, "cherry-pick", own)
        git(self.repo, "push", "origin", "main")
        inner = self.task / "wt" / "inner"
        git(self.repo, "worktree", "add", "-b", "inner", str(inner), "main")
        r = self.accept()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = r.stdout
        self.assertIn(f"removed=worktree\t{wt}\t{own}", out)
        self.assertIn(f"removed=worktree\t{inner}\t", out)
        self.assertIn(f"removed=branch\t{self.common}:feat\t{own}", out)
        self.assertIn(f"removed=branch\t{self.common}:inner\t", out)
        self.assertIn("accepted=tsk", out)
        report = out.index(f"report={self.task / 'report.md'}")
        self.assertLess(report, out.index(f"removed=dir\t{self.task}"))
        self.assertFalse(wt.exists())
        self.assertFalse(self.task.exists())
        self.assertEqual(self.branches(), ["main"])
        self.assertNotIn(str(wt), git(self.repo, "worktree", "list"))

    def test_unmerged_remote_copy_refused_with_hold_hint(self) -> None:
        wt = self.outside_worktree("feat")
        self.commit(wt, "f.txt", "feature\n")
        git(wt, "push", "origin", "feat")
        self.ledger(
            self.task, kind="remote-branch", repo=str(self.common), branch="feat"
        )
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"finding=remote-branch\t{self.common}:feat", r.stdout)
        self.assertIn(f"merged {self.common} feat main", r.stdout)
        self.assertNotIn("removed=", r.stdout)
        self.assertIn("feat", git(self.origin, "branch"))
        self.assertTrue(wt.exists())
        self.assertTrue(self.task.exists())

    def test_target_and_foreign_remote_branches_not_deleted(self) -> None:
        # Родитель проекта integration не в git.protected: учёт его ветви-копии
        # не даёт права удалить её в origin.
        duty = self.repo / ".duty"
        duty.mkdir()
        (duty / "duty.toml").write_text(
            '[git]\ndefault_parent = "integration"\n', encoding="utf-8"
        )
        git(self.repo, "push", "origin", "main:integration", "main:other")
        self.ledger(
            self.task, kind="remote-branch", repo=str(self.common), branch="integration"
        )
        self.ledger(
            self.task,
            kind="remote-branch",
            repo=str(self.common),
            branch="other",
            remote="upstream",
        )
        r = self.run_trees(
            "accept", str(self.task), "--root", str(self.repo), "--apply"
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"kept=remote-branch\t{self.common}:integration\tцель", r.stdout)
        self.assertIn(f"kept=remote-branch\t{self.common}:other\tremote", r.stdout)
        self.assertNotIn("removed=remote-branch", r.stdout)
        remote = git(self.origin, "branch", "--format=%(refname:short)").split()
        self.assertIn("integration", remote)
        self.assertIn("other", remote)

    def test_remote_branch_moved_after_check_is_kept(self) -> None:
        wt = self.base / "wt" / "feat"
        git(self.repo, "worktree", "add", "-b", "feat", str(wt), "main")
        self.commit(wt, "f.txt", "feature\n")
        git(wt, "push", "origin", "feat")
        git(self.repo, "merge", "--ff-only", "feat")
        git(self.repo, "push", "origin", "main")
        self.ledger(
            self.task, kind="remote-branch", repo=str(self.common), branch="feat"
        )
        module = load_trees()
        checked = module.build_plan

        def moved(task: Path, root: str | None):
            plan = checked(task, root)
            self.commit(wt, "late.txt", "после проверки\n")
            git(wt, "push", "origin", "feat")
            return plan

        mock.patch.object(module, "build_plan", moved).start()
        self.addCleanup(mock.patch.stopall)
        with mock.patch.dict(os.environ, self.env, clear=True):
            lines = list(module.accept(self.task, str(self.root), True))
        out = "\n".join(lines)
        self.assertIn(f"kept=remote-branch\t{self.common}:feat", out)
        self.assertIn("refused=tsk", out)
        self.assertIn("feat", git(self.origin, "branch"))
        self.assertTrue(self.task.exists())

    def test_bare_repo_and_local_origin_in_task_refused(self) -> None:
        mirror = self.task / "mirror.git"
        git(self.base, "clone", "--quiet", "--mirror", str(self.origin), str(mirror))
        clone = self.task / "c"
        git(self.base, "clone", "--quiet", str(mirror), str(clone))
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"finding=голый\t{mirror}\tunpushed", r.stdout)
        self.assertIn(f"finding=клон\t{clone}\tunpushed", r.stdout)
        self.assertTrue(mirror.is_dir() and clone.is_dir())

    def test_external_bare_clone_refused(self) -> None:
        bare = self.base / "ext.git"
        git(self.base, "clone", "--quiet", "--bare", str(self.origin), str(bare))
        self.ledger(self.task, kind="clone", path=str(bare))
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"\t{bare}\tunpushed: голый репозиторий", r.stdout)
        self.assertTrue(bare.is_dir())

    def test_external_clone_entry_without_repo_refused(self) -> None:
        plain = self.base / "plain"
        plain.mkdir()
        self.ledger(self.task, kind="clone", path=str(plain))
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(f"finding=clone\t{plain}\tне дерево git", r.stdout)
        self.assertTrue(plain.is_dir())

    def test_merged_remote_copy_removed(self) -> None:
        wt = self.outside_worktree("feat")
        own = self.commit(wt, "f.txt", "feature\n")
        git(wt, "push", "origin", "feat")
        git(self.repo, "merge", "--ff-only", "feat")
        git(self.repo, "push", "origin", "main")
        self.ledger(
            self.task, kind="remote-branch", repo=str(self.common), branch="feat"
        )
        r = self.accept()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"removed=remote-branch\t{self.common}:feat\t{own}", r.stdout)
        self.assertNotIn("feat", git(self.origin, "branch"))

    def test_old_task_without_ledger_prints_only(self) -> None:
        old = self.make_task("old", ledger=False)
        inner = old / "wt" / "x"
        git(self.repo, "worktree", "add", "-b", "x", str(inner), "main")
        r = self.accept(old, apply=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"plan=worktree\t{inner}", r.stdout)
        self.assertIn("dry_run=old", r.stdout)
        self.assertNotIn("removed=", r.stdout)
        self.assertTrue(inner.is_dir())
        self.assertIn("x", self.branches())
        self.assertEqual(
            self.pending_rows()["old"]["ledger"],
            "по содержимому",
            self.pending().stdout,
        )
        r = self.accept(old, apply=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(old.exists())
        self.assertNotIn("x", self.branches())

    def test_gone_objects_are_not_errors(self) -> None:
        self.ledger(self.task, kind="branch", repo=str(self.common), branch="nope")
        self.ledger(self.task, kind="dir", path=str(self.base / "missing"))
        r = self.accept()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"gone=branch\t{self.common}:nope", r.stdout)
        self.assertIn("accepted=tsk", r.stdout)

    def test_broken_ledger_refused(self) -> None:
        (self.task / "created.jsonl").write_text("{не json\n", encoding="utf-8")
        r = self.accept()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("строка 1 не разобрана", r.stdout)
        self.assertTrue(self.task.is_dir())


class HoldTest(AcceptBase):
    def hold(self, *lines: str) -> Path:
        path = self.task / "hold.md"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def assert_held(self) -> None:
        r = self.pending()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.pending_rows()["tsk"]["state"], "задержана")
        a = self.accept()
        self.assertEqual(a.returncode, 1, a.stdout)
        self.assertIn("finding=задача\ttsk\tзадержана", a.stdout)
        self.assertTrue(self.task.is_dir())

    def assert_lifted(self, hold: Path, condition: str) -> None:
        r = self.pending()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.pending_rows()["tsk"]["state"], "ждёт приёмки")
        self.assertIn(f"снята: {condition}", hold.read_text(encoding="utf-8"))

    def test_signal_condition(self) -> None:
        hold = self.hold("причина: ждёт набора", "условие: signal set-done")
        self.assert_held()
        signals = self.base / "signals"
        signals.mkdir()
        (signals / "set-done.json").write_text("{}", encoding="utf-8")
        self.assert_lifted(hold, "signal set-done")

    def test_branch_gone_condition(self) -> None:
        git(self.repo, "push", "origin", "main:copy")
        hold = self.hold(
            "причина: копия в origin", f"условие: branch-gone {self.repo} copy"
        )
        self.assert_held()
        git(self.repo, "push", "origin", "--delete", "copy")
        self.assert_lifted(hold, f"branch-gone {self.repo} copy")

    def test_merged_condition(self) -> None:
        wt = self.base / "feat"
        git(self.repo, "worktree", "add", "-b", "feat", str(wt), "main")
        self.commit(wt, "f.txt", "feature\n")
        git(wt, "push", "origin", "feat")
        cond = f"merged {self.repo} feat main"
        hold = self.hold("причина: ждёт слияния", f"условие: {cond}")
        self.assert_held()
        git(self.repo, "merge", "--ff-only", "feat")
        git(self.repo, "push", "origin", "main")
        self.assert_lifted(hold, cond)

    def test_project_condition(self) -> None:
        hook = self.root / ".duty" / "hold.d" / "stand-free"
        hook.parent.mkdir(parents=True)
        flag = self.base / "flag"
        hook.write_text(
            f'#!/bin/sh\n[ -e "{flag}" ] && [ "$1" = a ]\n', encoding="utf-8"
        )
        hook.chmod(0o755)
        hold = self.hold("причина: стенд", "условие: stand-free a")
        self.assert_held()
        flag.touch()
        self.assert_lifted(hold, "stand-free a")

    def test_pr_without_bitbucket_keeps_hold(self) -> None:
        self.hold("причина: pull request", "условие: pr repo#12")
        self.assert_held()
        self.assertIn("не проверяется", self.pending_rows()["tsk"]["reason"])

    def test_invalid_hold_is_not_a_hold(self) -> None:
        for lines in (
            ("условие: signal x",),
            ("причина: что-то", "условие: когда-нибудь"),
            ("причина: что-то", "условие: signal"),
        ):
            with self.subTest(lines=lines):
                self.hold(*lines)
                r = self.pending()
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                row = self.pending_rows()["tsk"]
                self.assertEqual(row["state"], "ждёт приёмки")
                self.assertIn("недействителен", row["reason"])

    def test_hold_command_exit_code(self) -> None:
        self.hold("причина: ждёт", "условие: signal later")
        r = self.run_trees("hold", str(self.task), "--root", str(self.root))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("действует", r.stdout)


class RecordTest(AcceptBase):
    def test_without_ledger_skipped(self) -> None:
        old = self.make_task("old", ledger=False)
        r = self.run_trees("record", str(old), "container", "name=x")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("учёт не ведётся", r.stderr)
        self.assertFalse((old / "created.jsonl").exists())

    def test_unknown_kind_and_missing_field(self) -> None:
        self.assertEqual(self.run_trees("record", str(self.task), "boat").returncode, 2)
        self.assertEqual(
            self.run_trees("record", str(self.task), "worktree", "path=/x").returncode,
            2,
        )

    def test_record_through_dutylib(self) -> None:
        r = self.run_trees(
            "record", str(self.task), "branch", f"repo={self.repo}", "branch=b1"
        )
        text = (self.task / "created.jsonl").read_text(encoding="utf-8")
        has_writer = "def record_created(" in (SCRIPTS / "dutylib.py").read_text(
            encoding="utf-8"
        )
        if has_writer:
            self.assertEqual(r.returncode, 0, r.stderr)
            entry = json.loads(text.splitlines()[-1])
            self.assertEqual(entry["repo"], str(self.common))
            self.assertEqual(entry["by"], "record")
        else:
            self.assertEqual(r.returncode, 2)
            self.assertIn("record_created", r.stderr)
            self.assertEqual(text, "")


if __name__ == "__main__":
    unittest.main()
